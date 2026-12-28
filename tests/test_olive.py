import json
from types import SimpleNamespace

import pytest

from verda.agency import olive, regions
from verda.agency.registry import ResourceBlocked


def _daily(days, tmax, tmin, rain=1.0, et0=2.0):
    out = {'time': days}
    for model in olive.MODELS:
        out[f'temperature_2m_max_{model}'] = [tmax] * len(days)
        out[f'temperature_2m_min_{model}'] = [tmin] * len(days)
        out[f'precipitation_sum_{model}'] = [rain] * len(days)
        out[f'et0_fao_evapotranspiration_sum_{model}'] = [et0] * len(days)
    return out


def test_tree_count_reads_digits_and_turkish_words():
    assert olive.tree_count('185 Ağaçlı Zeytinlik') == 185
    assert olive.tree_count('Bin Elli Üç Ağaçlı Zeytinlik') == 1053
    assert olive.tree_count('Üçyüzelli Ağaçlı Zeytinlik') == 350
    assert olive.tree_count('İki Yüz Ağaçlı Zeytinlik') == 200
    assert olive.tree_count('Zeytinlik') is None
    assert olive.tree_count('Çok Ağaçlı Zeytinlik') is None


def test_chill_hours_is_the_share_of_the_day_in_the_band():
    assert olive.chill_hours(0, 14.4) == pytest.approx(12.0)
    assert olive.chill_hours(10, 20) == 0
    assert olive.chill_hours(3, 3) == 24


def test_metrics_count_heat_flowering_frost_and_move_to_parcel_elevation():
    days = ['2041-05-10', '2041-07-20', '2042-01-05', '2042-12-01']
    m = olive.metrics(_daily(days, 38.0, -6.0))
    assert m['heat40_days'] == 0 and m['frost_days'] == 0
    hot = olive.metrics(_daily(days, 38.0, -6.0), shift=2.5)      # the cell is higher than the parcel
    assert hot['heat40_days'] == 2.0                               # 4 days over 2 years
    assert hot['flower35_days'] == 0.5                             # only 10 May is in the flowering window
    cold = olive.metrics(_daily(days, 38.0, -6.0), shift=-1.5)
    assert cold['frost_days'] == 2.0
    assert m['rain_mm'] == 2.0 and m['water_balance_mm'] == -2


def test_climate_is_fetched_once_per_cell_and_a_block_stays_until_the_owner_resumes(tmp_path):
    cache = tmp_path / 'climate.json'
    calls = []
    def fetch(url):
        calls.append(url)
        return {'elevation': 300.0, 'daily': _daily(['2041-07-01'], 39.0, 20.0)}
    a = olive.climate_at(37.51, 27.49, 100, cache_path=cache, fetch=fetch, sleep=lambda s: None)
    b = olive.climate_at(37.52, 27.51, 100, cache_path=cache, fetch=fetch, sleep=lambda s: None)
    assert len(calls) == 1 and 'models=' in calls[0]
    assert a['heat40_days'] == 1.0 and a['shift_c'] == pytest.approx(1.3)   # 200 m lower: warmer
    assert b['cell'] == a['cell']
    def blocked(url):
        raise ResourceBlocked('open_meteo_http_429')
    with pytest.raises(ResourceBlocked):
        olive.climate_at(38.4, 26.9, 100, cache_path=cache, fetch=blocked, sleep=lambda s: None)
    assert olive.climate_blocked(cache)['reason'] == 'open_meteo_http_429'
    with pytest.raises(ResourceBlocked):                                     # not asked again while stopped
        olive.climate_at(38.4, 26.9, 100, cache_path=cache, fetch=fetch, sleep=lambda s: None)
    assert len(calls) == 1
    assert olive.climate_at(37.5, 27.5, 100, cache_path=cache, fetch=blocked, sleep=lambda s: None)   # a kept cell still answers
    olive.resume_climate(cache)
    assert olive.climate_at(38.4, 26.9, 100, cache_path=cache, fetch=fetch, sleep=lambda s: None)
    assert len(calls) == 2


def test_climate_budget_leaves_the_rest_for_another_run(tmp_path):
    fetch = lambda url: {'elevation': 0, 'daily': _daily(['2041-07-01'], 30.0, 20.0)}
    budget = olive._Budget(1)
    assert olive.climate_at(37.5, 27.5, 0, cache_path=tmp_path / 'c.json', fetch=fetch, sleep=lambda s: None, budget=budget)
    assert olive.climate_at(39.5, 26.5, 0, cache_path=tmp_path / 'c.json', fetch=fetch, sleep=lambda s: None, budget=budget) is None


CLIMATE_GOOD = {'heat40_days': 1, 'flower35_days': 0, 'chill_hours': 400, 'frost_days': 0, 'rain_mm': 700}
SPEC = {**regions.REGIONS['latmos']}


def _row(**land):
    base = {'tkgm': 'found', 'official_area_m2': 50_000, 'property_type': '800 Ağaçlı Zeytinlik', 'parcel_url': 'https://parselsorgu.tkgm.gov.tr/#ara/idari/1/2/3',
            'parcel_key': '2/3', 'centre': [37.5, 27.5], 'says': {'areas': []},
            'terrain': {'elevation_m': 300, 'slope_pct': 10, 'faces': 'kuzey'}, 'road': {'verdict': 'corridor_candidate'}}
    base.update(land)
    return {'listing_id': '1300000001', 'town': 'soke', 'card': {'price_tl': 3_000_000, 'area_m2': 50_000, 'url': 'https://www.sahibinden.com/ilan/x-1300000001/detay'},
            'detail': {'attributes': {'tapu durumu': 'Müstakil Tapulu'}, 'neighborhood': 'Kisir Mh.'}, 'land': base}


def test_a_full_grove_gets_everything_but_the_unknown_variety():
    s = olive.score(_row(), SPEC, olive.criteria(), CLIMATE_GOOD, 100.0)
    assert s['total'] == 94.0 and s['known_max'] == 94 and not s['flags'] and not s['penalties']
    assert 'zeytin çeşidi (Memecik mi?)' in s['unknown']
    gi = next(p for p in s['parts'] if p['key'] == 'gi')
    assert gi['points'] == 3.0 and 'why' not in gi


def test_climate_is_information_only():
    crit = olive.criteria()
    hot = {**CLIMATE_GOOD, 'heat40_days': 30, 'rain_mm': 200}
    assert olive.score(_row(), SPEC, crit, hot, 100.0)['total'] == olive.score(_row(), SPEC, crit, CLIMATE_GOOD, 100.0)['total']
    info = {i['key']: i['value'] for i in olive.score(_row(), SPEC, crit, hot, 100.0)['info']}
    assert info['heat40_days'] == 30 and info['aspect'] == 'kuzey'


def test_tree_count_weighs_most():
    crit = olive.criteria()
    many = olive.score(_row(), SPEC, crit, None, 100.0)['total']
    none = olive.score(_row(property_type='Zeytinlik'), SPEC, crit, None, 100.0)['total']
    assert many - none == 20


def test_first_and_second_degree_sit_leave_the_list_and_third_or_nitelikli_cost_twenty():
    crit = olive.criteria()
    for status in ('1.Derece Doğal Sit Alanı', '2.Derece Doğal Sit Alanı', 'Kesin Korunacak Hassas Alan'):
        s = olive.score(_row(says={'areas': [{'status': status}]}), SPEC, crit, CLIMATE_GOOD, 100.0)
        assert s['excluded'] and any('elendi' in f['text'] for f in s['flags'])
    third = olive.score(_row(says={'areas': [{'status': '3.Derece Doğal Sit Alanı'}]}), SPEC, crit, CLIMATE_GOOD, 100.0)
    zone = olive.score(_row(says={'areas': [{'status': 'Nitelikli Doğal Koruma Alanı'}]}), SPEC, crit, CLIMATE_GOOD, 100.0)
    assert third['total'] == zone['total'] == 74.0 and not third['excluded'] and zone['penalties'][0]['points'] == -20
    soft = olive.score(_row(says={'areas': [{'status': 'Sürdürülebilir Koruma ve Kontrollü Kullanım Alanı'}]}), SPEC, crit, CLIMATE_GOOD, 100.0)
    assert soft['total'] == 94.0 and any('puan düşmedi' in f['text'] for f in soft['flags'])


def test_shared_deed_and_share_of_a_larger_parcel_are_flagged():
    row = _row(official_area_m2=400_000)
    row['detail']['attributes']['tapu durumu'] = 'Hisseli Tapu'
    s = olive.score(row, SPEC, olive.criteria(), CLIMATE_GOOD, 100.0)
    texts = ' '.join(f['text'] for f in s['flags'])
    assert 'ortaklı' in texts and 'pay satılıyor' in texts
    area = next(p for p in s['parts'] if p['key'] == 'area_donum')
    assert area['value'] == 50.0                     # the listing's land, not the whole parcel
    trees = next(p for p in s['parts'] if p['key'] == 'trees')
    assert trees['value'] == 100 and 'satılan paya' in trees['why']   # 800 trees on 400 dönüm, 50 sold


def test_unknown_values_give_no_points_and_are_listed():
    row = _row(terrain=None, says=None)
    s = olive.score(row, SPEC, olive.criteria(), None, 100.0)
    assert s['known_max'] < 100
    assert 'eğim %' in s['unknown'] and any('sit' in u for u in s['unknown'])


def test_milas_listings_carry_the_mining_law_question():
    row = _row()
    row['town'] = 'milas'
    s = olive.score(row, SPEC, olive.criteria(), CLIMATE_GOOD, 100.0)
    assert any('Geçici 45' in f['text'] for f in s['flags'])


def _store(tmp_path, rows):
    db = regions.region_db(tmp_path / 'regions.sqlite')
    for i, row in enumerate(rows):
        db.execute('INSERT INTO region_listings(region, listing_id, town, card, detail, first_seen, detail_at, land, land_at) VALUES(?,?,?,?,?,?,?,?,?)',
                   ('latmos', row['listing_id'], row['town'], json.dumps(row['card']), json.dumps(row['detail']), i, 10.0,
                    json.dumps(row['land']) if row['land'] else None, 20.0 if row['land'] else None))
    db.commit()
    return db


def test_rank_sorts_best_first_and_keeps_the_score_in_the_region_store(tmp_path, monkeypatch):
    monkeypatch.setattr(olive, 'climate_blocked', lambda *a: None)
    good, poor = _row(), _row(official_area_m2=16_000)
    poor['listing_id'], poor['card'] = '1300000002', {**poor['card'], 'area_m2': 16_000, 'price_tl': 3_000_000}
    db = _store(tmp_path, [poor, good])
    rows, stopped = olive.rank('latmos', db=db, climate=lambda *a, **k: CLIMATE_GOOD)
    assert stopped is None and [r['listing_id'] for r in rows] == ['1300000001', '1300000002']
    kept = json.loads(db.execute("SELECT score FROM region_listings WHERE listing_id='1300000001'").fetchone()[0])
    assert kept['total'] == rows[0]['score']['total'] and kept['climate'] == CLIMATE_GOOD
    line = olive.line(1, rows[0])
    assert 'TKGM https://parselsorgu' in line and 'Sahibinden https://www.sahibinden.com/ilan/x-1300000001/detay' in line


def test_enrich_reads_the_parcel_and_stops_at_a_block(tmp_path):
    first, second = _row(), _row()
    second['listing_id'] = '1300000002'
    for row in (first, second):
        row['land'] = None
        row['detail']['attributes'].update({'ada no': '101', 'parsel no': '2'})
    db = _store(tmp_path, [first, second])
    asked = []
    class Client:
        def lookup(self, args):
            asked.append(args)
            if len(asked) == 2:
                raise ResourceBlocked('tkgm_http_429')
            return {'found': True, 'parcel_key': '101/2', 'parcel_url': 'https://parselsorgu.tkgm.gov.tr/#ara/idari/9/101/2', 'official_area_m2': 50_000,
                    'property_type': 'Zeytinlik', 'geometry': {'ring': [[27.5, 37.5], [27.51, 37.5], [27.51, 37.51], [27.5, 37.5]]}}
    result = olive.enrich('latmos', db=db, client_for=lambda p, d: Client(), terrain=lambda ring: {'elevation_m': 250, 'slope_pct': 8})
    assert result == {'enriched': 1, 'waiting': 1, 'stopped': 'tkgm_http_429'}
    assert asked[0] == {'neighborhood': 'Kisir Mh.', 'parcel_key': '101/2'}
    land = json.loads(db.execute("SELECT land FROM region_listings WHERE listing_id='1300000001'").fetchone()[0])
    assert land['tkgm'] == 'found' and land['terrain']['elevation_m'] == 250 and land['centre'][0] > 37
    assert db.execute("SELECT land FROM region_listings WHERE listing_id='1300000002'").fetchone()[0] is None


def test_rank_command_prints_notes_then_one_line_per_listing():
    from verda.agency.commands import region_rank
    printed = []
    row = {**_row(), 'score': olive.score(_row(), SPEC, olive.criteria(), CLIMATE_GOOD, 100.0), 'climate': {**CLIMATE_GOOD}}
    args = SimpleNamespace(region='latmos', top=5, refresh=False, json=False, resume_climate=False)
    assert region_rank(args, rank=lambda region: ([row], 'open_meteo_http_429'), out=printed.append) == 0
    assert 'open_meteo_http_429' in printed[0]
    assert printed[1].startswith('1. 94') and '800 ağaç' in printed[1] and '🏅 Aydın Memecik Zeytinyağı (AB)' in printed[1] and 'Sahibinden' in printed[1]
    outside = {**_row(), 'town': 'mentese'}
    outside['score'] = olive.score(outside, SPEC, olive.criteria(), CLIMATE_GOOD, 100.0)
    assert '🏅' not in olive.line(1, outside)


def test_cheapness_weighs_most():
    crit = olive.criteria()
    cheap = olive.score(_row(), SPEC, crit, None, 100.0)['total']          # 60 TL/m² against a median of 100
    dear = olive.score(_row(), SPEC, crit, None, 40.0)['total']            # 1.5 times the median
    assert cheap - dear == 35


def test_an_enclosed_parcel_gets_no_road_points_and_a_red_flag():
    row = _row(road={'verdict': 'all_edges_numbered_neighbors'}, said={'road': {'value': 'var', 'quote': 'yola cepheli'}})
    s = olive.score(row, SPEC, olive.criteria(), None, 100.0)
    road = next(p for p in s['parts'] if p['key'] == 'road')
    assert road['points'] == 0 and 'satıcı yol var diyor' in ' '.join(f['text'] for f in s['flags'])
    unknown = olive.score(_row(road={'verdict': 'inconclusive'}), SPEC, olive.criteria(), None, 100.0)
    assert 'yol (kadastroda cephe)' in unknown['unknown']


def test_the_sellers_tree_count_and_variety_count_when_the_deed_has_none():
    row = _row(property_type='Zeytinlik', said={'trees': {'count': 400, 'quote': '400 kök zeytin'}, 'variety': {'value': 'Memecik', 'quote': 'memecik'}})
    s = olive.score(row, SPEC, olive.criteria(), None, 100.0)
    trees = next(p for p in s['parts'] if p['key'] == 'trees')
    variety = next(p for p in s['parts'] if p['key'] == 'variety')
    assert trees['value'] == 400 and trees['points'] == 10 and '400 kök zeytin' in trees['why']
    assert variety['points'] == 6


def test_read_texts_keeps_only_answers_whose_quote_is_in_the_text(tmp_path):
    row = _row()
    row['detail']['description'] = 'Bafa gölüne bakan 600 kök memecik zeytin, kuyusu var.'
    row['detail']['title'] = 'Satılık zeytinlik'
    db = _store(tmp_path, [row])
    asked = []
    class Provider:
        def generate(self, **kw):
            asked.append(kw)
            out = olive.SellerText(trees={'count': 600, 'quote': '600 kök memecik zeytin'}, variety={'value': 'Memecik', 'quote': 'memecik'},
                                   road={'value': 'var', 'quote': 'asfalta sıfır'}, water={'value': 'kuyu', 'quote': 'kuyusu var'})
            return SimpleNamespace(output=out)
    assert olive.read_texts('latmos', db=db, provider=Provider()) == {'read': 1, 'failed': []}
    said = json.loads(db.execute('SELECT land FROM region_listings').fetchone()[0])['said']
    assert said['trees']['count'] == 600 and said['water']['value'] == 'kuyu'
    assert 'road' not in said                                          # "asfalta sıfır" is not in the text: dropped
    assert asked[0]['output_type'] is olive.SellerText
    assert olive.read_texts('latmos', db=db, provider=Provider())['read'] == 0     # read once


def test_road_check_keeps_the_verdict_and_stops_at_a_block(tmp_path):
    first, second = _row(), _row()
    second['listing_id'] = '1300000002'
    for row in (first, second):
        row['land'].pop('road')
        row['land']['ring'] = [[27.5, 37.5], [27.51, 37.5], [27.51, 37.51], [27.5, 37.5]]
    db = _store(tmp_path, [first, second])
    seen = []
    def analyse(subject):
        seen.append(subject)
        if len(seen) == 2:
            raise ResourceBlocked('tkgm_http_403')
        return {'verdict': 'all_edges_numbered_neighbors', 'requests': 9}
    assert olive.road('latmos', db=db, analyse=analyse) == {'checked': 1, 'stopped': 'tkgm_http_403', 'pending_listing_id': '1300000002'}
    assert seen[0]['neighborhood_id'] == 1 and seen[0]['parcel_key'] == '2/3'
    land = json.loads(db.execute("SELECT land FROM region_listings WHERE listing_id='1300000001'").fetchone()[0])
    assert land['road']['verdict'] == 'all_edges_numbered_neighbors'


def test_read_texts_stops_after_three_failures_in_a_row_and_counts_tries(tmp_path):
    from verda.providers import ProviderError
    rows = []
    for i in range(6):
        row = _row()
        row['listing_id'] = f'130000001{i}'
        row['detail']['description'] = 'zeytinlik'
        rows.append(row)
    db = _store(tmp_path, rows)
    class Failing:
        calls = 0
        def generate(self, **kw):
            Failing.calls += 1
            raise ProviderError('codex_exit_1')
    assert len(olive.read_texts('latmos', db=db, provider=Failing())['failed']) == 3
    Failing.calls = 0
    olive.read_texts('latmos', db=db, provider=Failing(), limit=2)
    assert Failing.calls == 2


def test_seller_text_schema_is_strict():
    schema = olive.SellerText.model_json_schema()
    assert schema['additionalProperties'] is False and set(schema['required']) == {'trees', 'variety', 'road', 'water'}
    assert set(schema['$defs']['_Said']['required']) == {'value', 'quote'}
    assert all(set(v) == {'$ref'} for v in schema['properties'].values())     # a $ref alone: strict output refuses siblings


def test_road_check_fetches_a_missing_outline_first(tmp_path):
    row = _row()
    row['land'].pop('road')
    row['land']['parcel_url'] = 'https://parselsorgu.tkgm.gov.tr/#ara/idari/42/101/2'
    row['land'].pop('parcel_key')
    db = _store(tmp_path, [row])
    feature = {'type': 'Feature', 'properties': {'mahalleAd': 'Kisir', 'mahalleId': 42, 'adaNo': '101', 'parselNo': '2', 'alan': '50.000,00', 'nitelik': 'Zeytinlik'},
               'geometry': {'type': 'Polygon', 'coordinates': [[[27.5, 37.5], [27.51, 37.5], [27.51, 37.51], [27.5, 37.5]]]}}
    asked = []
    ring = lambda land: olive.parcel_ring(land, fetch=lambda url: asked.append(url) or feature, sleep=lambda s: None)
    seen_key = []
    result = olive.road('latmos', db=db, analyse=lambda subject: seen_key.append(subject['parcel_key']) or {'verdict': 'corridor_candidate'}, ring=ring)
    assert result['checked'] == 1 and asked[0].endswith('/parsel/42/101/2')
    assert seen_key == ['101/2']
    land = json.loads(db.execute('SELECT land FROM region_listings').fetchone()[0])
    assert land['ring'][0] == [27.5, 37.5] and land['road']['verdict'] == 'corridor_candidate'
    wrong = {**feature, 'properties': {**feature['properties'], 'parselNo': '9'}}
    assert olive.parcel_ring({'parcel_url': row['land']['parcel_url']}, fetch=lambda url: wrong, sleep=lambda s: None) is None


def _agency(tmp_path):
    from verda.agency.registry import AgencyConfig
    from verda.agency.store import AgencyStore
    store = AgencyStore(tmp_path / 'agency.sqlite', AgencyConfig(agents=(), tools=()), supervisor_agent=None)
    store.initialize()
    return store


def test_tkgm_lease_waits_for_datca_and_never_takes_a_stopped_source(tmp_path):
    store = _agency(tmp_path)
    with store.transaction() as con:
        con.execute("INSERT INTO resources(key, owner) VALUES('tkgm', 'datca-call')")
    clock = [1000.0]
    lease = olive.tkgm_lease(store, wait=30, sleep=lambda s: clock.__setitem__(0, clock[0] + s), now=lambda: clock[0])
    with pytest.raises(olive.SourceBusy, match='tkgm_busy'):
        with lease():
            pass
    with store.transaction() as con:
        con.execute("UPDATE resources SET owner=NULL, next_at=0 WHERE key='tkgm'")
    with lease():
        with store.transaction() as con:
            assert con.execute("SELECT owner FROM resources WHERE key='tkgm'").fetchone()[0].startswith('region:')
    with store.transaction() as con:
        row = con.execute("SELECT owner, next_at FROM resources WHERE key='tkgm'").fetchone()
        assert row['owner'] is None and row['next_at'] == clock[0] + olive.TKGM_GAP     # Datça's next call waits the usual pause
        con.execute("UPDATE resources SET halted='tkgm_http_403', next_at=0 WHERE key='tkgm'")
    with pytest.raises(olive.SourceBusy, match='halted'):
        with lease():
            pass


def test_daily_skips_sources_datca_has_stopped_and_stops_itself_on_a_block(tmp_path, monkeypatch):
    lease = olive.tkgm_lease
    monkeypatch.setattr(olive, 'tkgm_lease', lambda store: lease(store, gap=0))
    store = _agency(tmp_path)
    with store.transaction() as con:
        con.execute("INSERT INTO resources(key, halted) VALUES('sahibinden', 'session_lost')")
    blocks = tmp_path / 'blocks.json'
    calls = []
    row = _row()
    out = olive.daily('latmos', store, blocks=blocks, report=tmp_path / 'report.json', reset=lambda store: {'modem': 'no_command'},
                      scan=lambda: calls.append('scan') or {},
                      enrich_=lambda: calls.append('enrich') or {'enriched': 1, 'stopped': None},
                      outlines_=lambda: {'fetched': 0, 'stopped': None},
                      sit=lambda: calls.append('sit') or {'checked': 1},
                      read=lambda: calls.append('read') or {'read': 1},
                      rank_=lambda: (calls.append('rank') or [dict(row, score={'total': 50, 'flags': [], 'parts': {}})], None),
                      road_=lambda order: calls.append(('road', order)) or {'checked': 0, 'stopped': 'tkgm_http_403'})
    assert 'scan' not in calls and out['skipped']['sahibinden'] == 'halted:session_lost'
    assert ('road', ['1300000001']) in calls
    assert olive.channel_blocked(blocks)['tkgm']['reason'] == 'tkgm_http_403'
    calls.clear()
    out = olive.daily('latmos', store, blocks=blocks, report=None, scan=lambda: {}, enrich_=lambda: calls.append('enrich') or {}, outlines_=lambda: calls.append('outlines') or {},
                      sit=lambda: {'checked': 0}, read=lambda: {}, rank_=lambda: ([], None), road_=lambda o: calls.append('road') or {})
    assert calls == ['enrich', 'outlines'] and out['skipped']['tkgm'] == 'channel_stop:tkgm_http_403'      # parcels go on from the platform; only the owner's --resume lifts TKGM's stop
    assert olive.resume_channel('tkgm', path=blocks)['reason'] == 'tkgm_http_403' and olive.channel_blocked(blocks) == {}


def test_a_listing_in_the_owners_villages_is_marked_without_points():
    crit = olive.criteria()
    row = {'card': {'neighborhood': 'Aydın\nSöke\nKaygıllı Mh.'}, 'detail': {}}
    assert olive.preferred_village(row, 'Söke', crit) == 'Kaykıllı (Kaygıllı)'
    assert olive.preferred_village(row, 'Milas', crit) is None                          # same name elsewhere does not count
    assert olive.preferred_village({'detail': {'neighborhood': 'Şenköy Mh.'}}, 'Karpuzlu', crit) == 'Şenköy'
    assert regions.region('latmos')['admin']['bozdogan'] == ('Aydın', 'Bozdoğan')


def test_outlines_are_fetched_only_for_found_parcels_without_one(tmp_path):
    first, second = _row(), _row()
    second['listing_id'] = '1300000002'
    first['land'].pop('ring', None)
    second['land']['ring'] = [[27.5, 37.5], [27.51, 37.5], [27.51, 37.51], [27.5, 37.5]]
    db = _store(tmp_path, [first, second])
    asked = []
    got = olive.outlines('latmos', db=db, ring=lambda land: asked.append(land) or [[1, 1], [2, 1], [2, 2], [1, 1]])
    assert got == {'fetched': 1, 'stopped': None} and len(asked) == 1


def test_the_mugla_districts_are_searched_with_their_tkgm_names_and_villages():
    spec, crit = regions.region('latmos'), olive.criteria()
    assert spec['admin']['mentese'] == ('Muğla', 'Menteşe') and spec['towns']['kavaklidere'] == '/satilik-arsa/mugla-kavaklidere'
    assert olive.preferred_village({'detail': {'neighborhood': 'Yerkesik Mh.'}}, 'Menteşe', crit) == 'Yerkesik'
    assert 'Menteşe' not in crit['gi_areas']                                          # no registered olive-oil GI there


def test_the_northern_aydin_mountain_districts_are_configured_with_gi():
    spec, crit = regions.region('latmos'), olive.criteria()
    expected = {
        'germencik': 'Germencik', 'incirliova': 'İncirliova', 'efeler': 'Efeler', 'kosk': 'Köşk',
        'sultanhisar': 'Sultanhisar', 'nazilli': 'Nazilli', 'kuyucak': 'Kuyucak', 'buharkent': 'Buharkent',
    }
    for slug, district in expected.items():
        assert spec['towns'][slug] == f'/satilik-arsa/aydin-{slug}'
        assert spec['admin'][slug] == ('Aydın', district)
        assert crit['gi_areas'][district]['verified'] is True


def test_a_tkgm_stop_restarts_the_modem_and_the_step_goes_on(tmp_path, monkeypatch):
    lease = olive.tkgm_lease
    monkeypatch.setattr(olive, 'tkgm_lease', lambda store: lease(store, gap=0))
    enabled = {'tkgm_modem_reset': {'allowed': True}}
    store = _agency(tmp_path)
    blocks = tmp_path / 'blocks.json'
    answers = iter([{'enriched': 3, 'stopped': 'tkgm_http_403'}, {'enriched': 7, 'stopped': None}])
    resets = []
    out = olive.daily('latmos', store, crit=enabled, blocks=blocks, report=None, scan=lambda: {}, enrich_=lambda: next(answers),
                      outlines_=lambda: {'fetched': 0, 'stopped': None}, sit=lambda: {'checked': 0}, read=lambda: {},
                      rank_=lambda: ([], None), road_cap=0, reset=lambda store: resets.append(1) or {'modem': 'reset', 'probe': 'ok'})
    assert resets == [1] and out['enrich'] == {'enriched': 7, 'stopped': None} and olive.channel_blocked(blocks) == {}
    # a restart after which TKGM still refuses: the channel stops TKGM and waits for the owner
    answers = iter([{'enriched': 0, 'stopped': 'tkgm_http_403'}])
    out = olive.daily('latmos', store, crit=enabled, blocks=blocks, report=None, scan=lambda: {}, enrich_=lambda: next(answers),
                      outlines_=lambda: {}, sit=lambda: {'checked': 0}, read=lambda: {}, rank_=lambda: ([], None), road_cap=0,
                      reset=lambda store: {'modem': 'reset', 'probe': 'blocked'})
    assert olive.channel_blocked(blocks)['tkgm']['reason'] == 'tkgm_http_403' and out['modem'][0]['probe'] == 'blocked'


def test_a_neighbourhood_tkgm_writes_differently_is_kept_under_tkgms_name_only_when_the_area_matches():
    names = ['Aşağıgörle', 'Yukarıgörle', 'Gözkayası', 'Sazlıköy', 'Çeşme', 'Bağ.Yeniköy', 'Yenicami', 'Yeniköy Merkez', 'Yenikent']
    assert olive.name_candidates('Gözkaya Mh.', names) == ['Gözkayası']
    assert olive.name_candidates('Görle', names) == ['Aşağıgörle', 'Yukarıgörle']
    assert olive.name_candidates('Çeşmeköy', names) == ['Çeşme']
    assert olive.name_candidates('Kaygıllı', names) == []

    class Tk:
        def neighborhood_names(self):
            return names
        def lookup(self, args):
            area = {'Aşağıgörle': 25000.0, 'Yukarıgörle': 31000.0}.get(args['neighborhood'])
            return {'found': area is not None, 'official_area_m2': area}
    args = {'neighborhood': 'Görle', 'ada': '101', 'parsel': '5'}
    found, note = olive._lookup_by_tkgm_name(Tk(), args, {'area_m2': 25000})
    assert found['official_area_m2'] == 25000.0 and note['tkgm_name'] == 'Aşağıgörle'
    found, note = olive._lookup_by_tkgm_name(Tk(), args, {'area_m2': 40000})              # no area agrees: not kept
    assert found == {'found': False} and note['tkgm_name'] is None and len(note['tkgm_names_tried']) == 2


def test_a_share_sale_is_taken_off_the_list_by_deed_title_or_area():
    """The owner, 14 Dec 2026: "Hisseli satışları ele". The record is kept; the listing leaves the ranking."""
    assert olive.share_sale({}, {'attributes': {'tapu durumu': 'Hisseli Tapu'}}, {}) == 'tapu durumu: Hisseli Tapu'
    assert olive.share_sale({'title': 'Satılık HİSSELİ zeytinlik'}, {}, {}) == 'ilan başlığı hisseli diyor'
    assert olive.share_sale({'area_m2': 20000.0}, {}, {'official_area_m2': 80000.0}).startswith('ilan alanı')
    assert olive.share_sale({'area_m2': 79000.0}, {'attributes': {'tapu durumu': 'Müstakil Tapulu'}}, {'official_area_m2': 80000.0}) is None


def test_quarries_and_turbines_near_a_parcel_are_warnings_on_the_card(tmp_path):
    """The owner, 14 Dec 2026: a quarry near an olive grove matters (dust, trucks, a licence that grows). Measured, shown, no points."""
    from verda.agency import nearby
    ring = [[27.0, 37.0], [27.002, 37.0], [27.002, 37.002], [27.0, 37.002], [27.0, 37.0]]      # ~180 x 220 m
    quarry = [[27.010, 37.0], [27.012, 37.0], [27.012, 37.002], [27.010, 37.002], [27.010, 37.0]]  # ~710 m east
    far = [[27.5, 37.5], [27.51, 37.5], [27.51, 37.51], [27.5, 37.5]]
    data = {'quarries': [quarry, far], 'winds': [[27.003, 37.003]]}
    got = nearby.distances(ring, data)
    assert 0.65 < got['quarry_km'] < 0.75 and got['quarries_2km'] == 1 and got['wind_km'] < 0.2
    over = nearby.distances(ring, {'quarries': [[[26.999, 36.999], [27.001, 36.999], [27.001, 37.001], [26.999, 37.001]]], 'winds': []})
    assert over['quarry_km'] == 0.0 and over['wind_km'] is None
    texts = [f['text'] for f in nearby.flags({'nearby': got})]
    assert texts[0].startswith('açık ocak/maden 7') and 'rüzgâr türbini' in texts[1]
    assert nearby.flags({'nearby': {'quarry_km': 5.0, 'wind_km': 3.0}}) == []
    assert nearby.flags({'nearby': over})[0]['text'].startswith('açık ocak/maden parselde ya da bitişiğinde')


def test_the_map_layer_is_fetched_once_a_week_and_a_refusal_stops_the_step(tmp_path):
    import urllib.error
    from verda.agency import nearby
    calls = []
    def fetch(bbox):
        calls.append(bbox)
        return {'elements': [{'type': 'way', 'tags': {'landuse': 'quarry'}, 'geometry': [{'lon': 1, 'lat': 2}, {'lon': 1.1, 'lat': 2}, {'lon': 1, 'lat': 2.1}]},
                             {'type': 'node', 'lon': 3, 'lat': 4, 'tags': {'power': 'generator', 'generator:source': 'wind'}}]}
    path = tmp_path / 'layer.json'
    a = nearby.layer(path, '0,0,5,5', now=lambda: 100.0, fetch=fetch)
    b = nearby.layer(path, '0,0,5,5', now=lambda: 100.0 + 86400, fetch=fetch)
    assert len(calls) == 1 and a['quarries'] == b['quarries'] and a['winds'] == [[3, 4]]
    nearby.layer(path, '0,0,5,5', now=lambda: 100.0 + 8 * 86400, fetch=fetch)
    assert len(calls) == 2
    def refuse(bbox):
        raise urllib.error.HTTPError('u', 429, 'slow down', {}, None)
    from verda.agency import regions
    class S:
        path = tmp_path / 'other' / 'agency.sqlite'
    S.path.parent.mkdir()
    db = regions.region_db(S.path)
    db.execute('INSERT INTO region_listings(region, listing_id, town, land) VALUES(?,?,?,?)',
               ('latmos', '9000000001', 'milas', json.dumps({'ring': [[1.0, 2.0], [1.001, 2.0], [1.001, 2.001], [1.0, 2.0]]})))
    assert nearby.run('latmos', S, db=db, fetch=refuse)['stopped'] == 'overpass_http_429'
    near = nearby.run('latmos', S, db=db, fetch=fetch)
    assert near['checked'] == 1 and near['near_quarry'] == ['9000000001']
    assert json.loads(db.execute('SELECT land FROM region_listings').fetchone()[0])['nearby']['quarry_km'] == 0.0
    asked = len(calls)
    assert nearby.run('latmos', S, db=db, fetch=refuse) == {'checked': 0, 'near_quarry': [], 'stopped': None}   # nothing new: the map is not asked
    assert len(calls) == asked and nearby.run('latmos', S, db=db, fetch=fetch, again=True)['checked'] == 1
