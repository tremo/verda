"""Tests for olive pipeline upgrades: duplicate parcel reuse, <15d exclusion, typo median protection,
quarry deprioritization in road checks, daily read/photo ordering, and tarla/arsa olive scans. All data is synthetic."""
import json

from verda.agency import emlakjet, hepsiemlak, olive, regions
from verda.agency.registry import AgencyConfig
from verda.agency.store import AgencyStore


def _store(tmp_path, rows):
    db = regions.region_db(tmp_path / 'agency.sqlite')
    for i, r in enumerate(rows):
        db.execute(
            'INSERT INTO region_listings(region, listing_id, town, card, detail, land, first_seen, detail_at, land_at) '
            'VALUES(?,?,?,?,?,?,?,?,?)',
            (
                'latmos', r['id'], r['town'], json.dumps(r['card']), json.dumps(r['detail']),
                json.dumps(r['land']) if r.get('land') is not None else None,
                float(i), 10.0, 20.0 if r.get('land_at') else None,
            ),
        )
    db.commit()
    return db


def test_enrich_and_road_reuse_known_parcel_without_external_queries(tmp_path):
    donor_land = {
        'tkgm': 'found', 'parcel_key': '101/5', 'parcel_url': 'https://parselsorgu.tkgm.gov.tr/#ara/idari/1/101/5',
        'official_area_m2': 30_000.0, 'property_type': 'Zeytinlik', 'centre': [37.5, 27.8],
        'ring': [[27.8, 37.5], [27.81, 37.5], [27.81, 37.51], [27.8, 37.5]],
        'terrain': {'elevation_m': 320, 'slope_pct': 12},
        'says': {'areas': [], 'class': 'none'}, 'nearby': {'quarry_km': 7.0},
        'trees_sat': {'large': 300, 'all': 340},
        'road': {'verdict': 'corridor_candidate', 'requests': 4},
        'said': {'trees': {'count': 999, 'quote': 'donor only'}},
    }
    db = _store(tmp_path, [
        {'id': '9000000001', 'town': 'cine', 'card': {'area_m2': 30_000, 'price_tl': 3e6},
         'detail': {'neighborhood': 'Örnek Mh.', 'attributes': {'ada no': '101', 'parsel no': '5'}},
         'land': donor_land, 'land_at': True},
        {'id': 'he:90001-101', 'town': 'cine', 'card': {'area_m2': 30_000, 'price_tl': 3e6},
         'detail': {'neighborhood': 'Örnek', 'attributes': {'ada no': '101', 'parsel no': '5'}},
         'land': {'said': {'trees': {'count': 250, 'quote': '250 ağaç'}}}, 'land_at': False},
    ])
    class NeverCalled:
        def lookup(self, args):
            raise AssertionError('should have reused donor land')
    res = olive.enrich('latmos', db=db, client_for=lambda p, d: NeverCalled(), terrain=lambda r: {})
    assert res['enriched'] == 1 and res['reused'] == 1 and res['stopped'] is None
    land = json.loads(db.execute("SELECT land FROM region_listings WHERE listing_id='he:90001-101'").fetchone()[0])
    assert land['reused_from'] == '9000000001' and land['official_area_m2'] == 30_000.0
    assert land['road']['verdict'] == 'corridor_candidate'
    assert land['said']['trees']['count'] == 250                      # listing's own text preserved, not donor's

    # road() also reuses existing road verdict on duplicate parcel_url with zero probes
    db.execute("UPDATE region_listings SET land=json_remove(land, '$.road') WHERE listing_id='he:90001-101'")
    db.commit()
    road_res = olive.road('latmos', db=db, analyse=lambda s: (_ for _ in ()).throw(AssertionError('no probe')))
    assert road_res == {'checked': 1, 'stopped': None}
    land2 = json.loads(db.execute("SELECT land FROM region_listings WHERE listing_id='he:90001-101'").fetchone()[0])
    assert land2['road']['verdict'] == 'corridor_candidate' and land2['road']['reused'] is True


def test_small_official_parcel_is_excluded_and_area_typo_does_not_skew_median(tmp_path, monkeypatch):
    monkeypatch.setattr(olive, 'climate_blocked', lambda *a: None)
    db = _store(tmp_path, [
        # 5 dönüm parcel entered as 500 dönüm (x100 decimal typo): MUST be excluded
        {'id': '9000000010', 'town': 'soke', 'card': {'area_m2': 500_000, 'price_tl': 350_000},
         'detail': {'attributes': {}},
         'land': {'tkgm': 'found', 'official_area_m2': 5_000, 'property_type': 'Zeytinlik', 'says': {'areas': []}}, 'land_at': True},
        # Unverified x1000 decimal typo: warned and excluded from median_m2
        {'id': '9000000011', 'town': 'soke', 'card': {'area_m2': 2_000_000, 'price_tl': 3_000_000},
         'detail': {'attributes': {}}, 'land': None, 'land_at': False},
        # Multi-parcel sale: one 11.4d parcel entered on a 39d listing (ratio 3.4x, NOT x100): MUST NOT be excluded!
        {'id': '9000000013', 'town': 'cine', 'card': {'area_m2': 39_000, 'price_tl': 4_000_000},
         'detail': {'attributes': {}},
         'land': {'tkgm': 'found', 'official_area_m2': 11_400, 'property_type': 'Zeytinlik', 'says': {'areas': []}}, 'land_at': True},
        # Normal 30 dönüm parcel (100 TL/m²)
        {'id': '9000000012', 'town': 'soke', 'card': {'area_m2': 30_000, 'price_tl': 3_000_000},
         'detail': {'attributes': {}}, 'land': {'tkgm': 'found', 'official_area_m2': 30_000, 'property_type': 'Zeytinlik', 'says': {'areas': []}}, 'land_at': True},
    ])
    ranked, _ = olive.rank('latmos', db=db, climate=lambda *a, **k: None)
    ids = [r['listing_id'] for r in ranked]
    assert '9000000010' not in ids                                    # 5d x100 decimal typo excluded
    assert '9000000013' in ids                                        # 39d multi-parcel preserved!
    by_id = {r['listing_id']: r for r in ranked}
    assert any('çoklu parsel' in f['text'] for f in by_id['9000000013']['score']['flags'])
    assert any('yazım hatası' in f['text'] for f in by_id['9000000011']['score']['flags'])


def test_road_deprioritizes_parcels_near_quarries_unless_shortlisted(tmp_path):
    ring = [[27.5, 37.5], [27.51, 37.5], [27.51, 37.51], [27.5, 37.5]]
    base_land = lambda n, q: {'tkgm': 'found', 'parcel_key': f'1/{n}', 'parcel_url': f'https://parselsorgu.tkgm.gov.tr/#ara/idari/1/1/{n}',
                              'ring': ring, 'nearby': {'quarry_km': q}}
    db = _store(tmp_path, [
        {'id': '9000000021', 'town': 'cine', 'card': {}, 'detail': {}, 'land': base_land(1, 0.9), 'land_at': True},
        {'id': '9000000022', 'town': 'cine', 'card': {}, 'detail': {}, 'land': base_land(2, 6.5), 'land_at': True},
        {'id': '9000000023', 'town': 'cine', 'card': {}, 'detail': {}, 'land': base_land(3, 1.1), 'land_at': True},
    ])
    regions.set_decision(db, 'latmos', '9000000023', 'shortlist', 't1', 1.0)
    seen = []
    olive.road('latmos', db=db, order=['9000000021', '9000000022', '9000000023'],
               analyse=lambda s: seen.append(s['parcel_key']) or {'verdict': 'corridor_candidate'})
    # Clean 1/2 and shortlisted 1/3 go BEFORE quarry-adjacent 1/1
    assert seen == ['1/2', '1/3', '1/1']


def test_daily_runs_read_and_photos_before_enrich(tmp_path, monkeypatch):
    lease = olive.tkgm_lease
    monkeypatch.setattr(olive, 'tkgm_lease', lambda store: lease(store, gap=0))
    store = AgencyStore(tmp_path / 'agency.sqlite', AgencyConfig(agents=(), tools=()), supervisor_agent=None)
    store.initialize()
    order = []
    olive.daily('latmos', store, blocks=tmp_path / 'blocks.json', report=None,
                scan=lambda: {}, emlakjet_=lambda: {}, hepsiemlak_=lambda: {},
                read=lambda: order.append('read') or {'read': 1},
                photos_=lambda: order.append('photos') or {'reviewed': 1},
                enrich_=lambda: order.append('enrich') or {'enriched': 1, 'stopped': None},
                outlines_=lambda: {'fetched': 0}, sit=lambda: {'checked': 0},
                trees_=lambda: {}, nearby_=lambda: {}, road_=lambda o: {'checked': 0},
                rank_=lambda: ([], None))
    assert order == ['read', 'photos', 'enrich']


def test_emlakjet_and_hepsiemlak_include_olive_titled_tarla_in_core_towns(tmp_path):
    db = regions.region_db(tmp_path / 'agency.sqlite')
    # Emlakjet: zeytinlik has 0 cards, tarla has 1 olive-titled card + 1 plain field card, arsa has 0 cards
    ej_tarla = '<html><script type="application/ld+json">' + json.dumps({'@graph': [
        {'@type': 'RealEstateListing', 'name': 'Satılık Zeytin Tarlası', 'url': 'https://www.emlakjet.com/ilan/zeytin-tarlasi-90005001',
         'offers': {'price': 4_000_000}, 'additionalProperty': [{'name': 'Metrekare', 'value': '30000 m²'}, {'name': 'Konum', 'value': 'Örnek, Çine'}]},
        {'@type': 'RealEstateListing', 'name': 'Satılık Boş Tarla', 'url': 'https://www.emlakjet.com/ilan/bos-tarla-90005002',
         'offers': {'price': 4_000_000}, 'additionalProperty': [{'name': 'Metrekare', 'value': '30000 m²'}, {'name': 'Konum', 'value': 'Örnek, Çine'}]},
    ]}, ensure_ascii=False) + '</script></html>'
    ej_pages = {
        'https://www.emlakjet.com/satilik-zeytinlik/aydin-cine': '<html></html>',
        'https://www.emlakjet.com/satilik-tarla/aydin-cine': ej_tarla,
        'https://www.emlakjet.com/satilik-arsa/aydin-cine': '<html></html>',
    }
    res = emlakjet.scan('latmos', db=db, fetch=lambda u: ej_pages[u], sleep=lambda s: None, towns=['cine'], read_details=False, include_land=True)
    assert res['cards_matched'] == 1
    assert [r[0] for r in db.execute("SELECT listing_id FROM region_listings WHERE listing_id LIKE 'ej:%'")] == ['ej:90005001']

    # Hepsiemlak: tarla has 1 olive-titled card + 1 plain field card
    he_tarla = '<html><script type="application/ld+json">' + json.dumps({'@graph': [{'@type': 'ItemList', 'itemListElement': [
        {'@type': 'ListItem', 'item': {'@type': 'RealEstateListing', 'name': 'Zeytin Tarlası', 'url': 'https://www.hepsiemlak.com/aydin-cine-ornek-satilik/tarla/90005-101',
         'offers': {'price': 5_000_000}, 'about': {'address': {'streetAddress': 'Örnek, Çine/Aydın'}, 'additionalProperty': [{'name': 'Net Alan', 'value': 60000}]}}},
        {'@type': 'ListItem', 'item': {'@type': 'RealEstateListing', 'name': 'Boş Tarla', 'url': 'https://www.hepsiemlak.com/aydin-cine-ornek-satilik/tarla/90005-102',
         'offers': {'price': 5_000_000}, 'about': {'address': {'streetAddress': 'Örnek, Çine/Aydın'}, 'additionalProperty': [{'name': 'Net Alan', 'value': 60000}]}}},
    ]}]}, ensure_ascii=False) + '</script></html>'
    he_pages = {
        'https://www.hepsiemlak.com/cine-satilik/zeytinlik': '<html></html>',
        'https://www.hepsiemlak.com/cine-satilik/tarla': he_tarla,
        'https://www.hepsiemlak.com/cine-satilik/arsa': '<html></html>',
    }
    res2 = hepsiemlak.scan('latmos', db=db, fetch=lambda u: he_pages[u], sleep=lambda s: None, towns=['cine'], read_details=False, include_land=True)
    assert res2['cards_matched'] == 1
    assert [r[0] for r in db.execute("SELECT listing_id FROM region_listings WHERE listing_id LIKE 'he:%'")] == ['he:90005-101']


def test_elevation_band_covers_616m_and_frost_days_emit_warning_without_changing_points():
    spec, crit = regions.region('latmos'), olive.criteria()
    base = {'listing_id': '9000000099', 'town': 'cine', 'card': {'price_tl': 3_000_000, 'area_m2': 30_000},
            'detail': {'attributes': {'tapu durumu': 'Müstakil Tapulu'}},
            'land': {'tkgm': 'found', 'official_area_m2': 30_000, 'property_type': 'Zeytinlik',
                     'says': {'areas': []}, 'terrain': {'elevation_m': 616, 'slope_pct': 16}}}
    s_mild = olive.score(base, spec, crit, {'frost_days': 1.6, 'heat40_days': 3.2}, 100.0)
    s_hard = olive.score(base, spec, crit, {'frost_days': 4.7, 'heat40_days': 0.2}, 100.0)
    elev = next(p for p in s_mild['parts'] if p['key'] == 'elevation')
    assert elev['points'] == 3.0                                      # 616 m gets full elevation points in 200-650 m band
    assert s_mild['total'] == s_hard['total']                         # climate still gives no points, only flags
    assert any(f['tone'] == 'warn' and 'kış donu' in f['text'] for f in s_mild['flags'])
    assert any(f['tone'] == 'bad' and 'yüksek kış donu' in f['text'] for f in s_hard['flags'])
    high = {**base, 'land': {**base['land'], 'terrain': {'elevation_m': 1086, 'slope_pct': 25}}}
    elev_high = next(p for p in olive.score(high, spec, crit, None, 100.0)['parts'] if p['key'] == 'elevation')
    assert elev_high['points'] == 0.0                                 # 1086 m still gets 0 points
