"""Emlakjet read-only scanner for the olive-grove channel (agency/emlakjet.py). All data is synthetic."""
import json

import pytest

from verda.agency import emlakjet, olive, regions
from verda.agency.registry import AgencyConfig, ResourceBlocked
from verda.agency.store import AgencyStore


def _search_html(items, *, next_page=None):
    graph = {'@context': 'https://schema.org', '@graph': items}
    link = f'<a href="/satilik-zeytinlik/aydin-cine?sayfa={next_page}">Sonraki</a>' if next_page else ''
    return f'<html><head><script type="application/ld+json">{json.dumps(graph, ensure_ascii=False)}</script></head><body>{link}</body></html>'


def _search_item(lid, *, title='Örnek Zeytinlik', price=4_500_000, area='35000 m²', konum='Örnek Mahallesi, Çine'):
    url = f'https://www.emlakjet.com/ilan/ornek-zeytinlik-{lid}'
    return {
        '@type': 'RealEstateListing',
        'name': title,
        'url': url,
        'image': f'https://imaj.emlakjet.com/resize/640/0/listing/{lid}/photo1.jpg',
        'datePosted': '2026-12-01',
        'offers': {'@type': 'Offer', 'price': price, 'priceCurrency': 'TRY'},
        'additionalProperty': [
            {'@type': 'PropertyValue', 'name': 'İlan Tipi', 'value': 'Satılık Zeytinlik'},
            {'@type': 'PropertyValue', 'name': 'Konum', 'value': konum},
            {'@type': 'PropertyValue', 'name': 'Metrekare', 'value': area},
        ],
    }


def _detail_html(lid, *, ada='101', parsel='5', tapu='Müstakil Tapulu', area=35000, price=4_500_000, desc='500 kök memecik zeytin.'):
    url = f'https://www.emlakjet.com/ilan/ornek-zeytinlik-{lid}'
    graph = {
        '@context': 'https://schema.org',
        '@graph': [
            {
                '@type': 'Product',
                'url': url,
                'name': 'Örnek Zeytinlik',
                'description': desc,
                'image': [f'https://imaj.emlakjet.com/listing/{lid}/photo1.jpg'],
                'offers': {'@type': 'Offer', 'price': price, 'priceCurrency': 'TRY'},
            },
            {
                '@type': 'RealEstateListing',
                'url': url,
                'name': 'Örnek Zeytinlik',
                'identifier': {'@type': 'PropertyValue', 'name': 'İlan Numarası', 'value': str(lid)},
                'datePosted': '2026-12-01T10:00:00+03:00',
                'image': [f'https://imaj.emlakjet.com/listing/{lid}/photo1.jpg'],
                'mainEntity': {
                    '@type': 'Accommodation',
                    'address': {'@type': 'PostalAddress', 'streetAddress': 'Örnek Mahallesi', 'addressLocality': 'Çine'},
                    'floorSize': {'@type': 'QuantitativeValue', 'value': area},
                    'additionalProperty': [
                        {'@type': 'PropertyValue', 'name': 'Metrekare', 'value': f'{area} m²'},
                        {'@type': 'PropertyValue', 'name': 'Tapu Durumu', 'value': tapu},
                        {'@type': 'PropertyValue', 'name': 'Ada', 'value': ada},
                        {'@type': 'PropertyValue', 'name': 'Parsel', 'value': parsel},
                        {'@type': 'PropertyValue', 'name': 'İmar Durumu', 'value': 'Zeytinlik'},
                    ],
                },
            },
        ],
    }
    return f'<html><head><script type="application/ld+json">{json.dumps(graph, ensure_ascii=False)}</script></head><body></body></html>'


def test_town_url_maps_region_towns_and_pages():
    assert emlakjet.town_url('latmos', 'cine') == 'https://www.emlakjet.com/satilik-zeytinlik/aydin-cine'
    assert emlakjet.town_url('latmos', 'milas', page=2) == 'https://www.emlakjet.com/satilik-zeytinlik/mugla-milas?sayfa=2'
    with pytest.raises(ValueError):
        emlakjet.town_url('latmos', 'datca')


def test_parse_search_filters_area_and_budget_and_detects_pagination():
    html = _search_html([
        _search_item('90000001', price=4_000_000, area='25.000 m²'),
        _search_item('90000002', price=2_000_000, area='8.500 m²'),      # too small
        _search_item('90000003', price=12_000_000, area='40000 m²'),    # over budget
    ], next_page=2)
    parsed = emlakjet.parse_search(html, page=1, min_area_m2=20_000, max_price_tl=9_000_000)
    assert parsed['total_cards'] == 3 and parsed['has_more'] is True
    assert [c['listing_id'] for c in parsed['cards']] == ['ej:90000001']
    assert parsed['cards'][0]['area_m2'] == 25000.0 and parsed['cards'][0]['neighborhood'] == 'Örnek Mahallesi'


def test_parse_detail_extracts_parcel_deed_description_and_photos():
    card = {'listing_id': 'ej:90000001', 'url': 'https://www.emlakjet.com/ilan/ornek-zeytinlik-90000001',
            'title': 'Örnek Zeytinlik', 'price_tl': 4_500_000.0, 'area_m2': 35000.0, 'neighborhood': 'Örnek Mahallesi',
            'photos': ['https://imaj.emlakjet.com/resize/640/0/listing/90000001/photo1.jpg']}
    detail = emlakjet.parse_detail(_detail_html('90000001'), card)
    assert detail['attributes']['ada no'] == '101' and detail['attributes']['parsel no'] == '5'
    assert detail['attributes']['tapu durumu'] == 'Müstakil Tapulu'
    assert detail['description'] == '500 kök memecik zeytin.'
    assert olive._parcel_args(detail, card) == {'neighborhood': 'Örnek Mahallesi', 'ada': '101', 'parsel': '5'}
    assert olive.photos_of({'card': card, 'detail': detail}) == [{
        'thumb': 'https://imaj.emlakjet.com/resize/640/0/listing/90000001/photo1.jpg',
        'full': 'https://imaj.emlakjet.com/listing/90000001/photo1.jpg',
    }]


def test_scan_reads_details_isolates_mark_gone_and_stops_on_block(tmp_path):
    db = regions.region_db(tmp_path / 'agency.sqlite')
    # Existing Sahibinden listing in the same town must NEVER be marked gone by an Emlakjet scan
    shb_card = {'listing_id': '9000000099', 'title': 'Sahibinden ilan', 'url': 'https://www.sahibinden.com/ilan/x-9000000099/detay',
                'price_tl': 3_000_000.0, 'area_m2': 25_000.0}
    regions.remember_cards(db, 'latmos', 'cine', [shb_card], now=1.0)
    # Existing Emlakjet listing that disappeared from Emlakjet results MUST be marked gone
    old_ej = {'listing_id': 'ej:90000002', 'title': 'Eski Emlakjet', 'url': 'https://www.emlakjet.com/ilan/eski-90000002',
              'price_tl': 3_000_000.0, 'area_m2': 25_000.0}
    regions.remember_cards(db, 'latmos', 'cine', [old_ej], now=1.0)

    pages = {
        'https://www.emlakjet.com/satilik-zeytinlik/aydin-cine': _search_html([_search_item('90000001')]),
        'https://www.emlakjet.com/ilan/ornek-zeytinlik-90000001': _detail_html('90000001'),
    }
    res = emlakjet.scan('latmos', db=db, fetch=lambda u: pages[u], sleep=lambda s: None, towns=['cine'], include_land=False)
    assert res['stopped'] is None and res['cards_matched'] == 1 and res['details_read'] == 1 and res['gone'] == 1
    assert db.execute("SELECT gone FROM region_listings WHERE listing_id='9000000099'").fetchone()[0] == 0
    assert db.execute("SELECT gone FROM region_listings WHERE listing_id='ej:90000002'").fetchone()[0] == 1
    assert db.execute("SELECT gone FROM region_listings WHERE listing_id='ej:90000001'").fetchone()[0] == 0

    # Conversely, Sahibinden's mark_gone(prefix='') must never mark Emlakjet rows gone
    assert regions.mark_gone(db, 'latmos', 'cine', [], prefix='') == 1
    assert db.execute("SELECT gone FROM region_listings WHERE listing_id='9000000099'").fetchone()[0] == 1
    assert db.execute("SELECT gone FROM region_listings WHERE listing_id='ej:90000001'").fetchone()[0] == 0

    # 403/CAPTCHA stops immediately without trying further towns
    asked = []
    def blocked(url):
        asked.append(url)
        raise ResourceBlocked('emlakjet_http_403')
    stopped = emlakjet.scan('latmos', db=db, fetch=blocked, sleep=lambda s: None, towns=['cine', 'soke'])
    assert stopped['stopped'] == 'emlakjet_http_403' and len(asked) == 1


def test_daily_stops_only_emlakjet_channel_and_board_flags_cross_site_duplicates(tmp_path, monkeypatch):
    lease = olive.tkgm_lease
    monkeypatch.setattr(olive, 'tkgm_lease', lambda store: lease(store, gap=0))
    store = AgencyStore(tmp_path / 'agency.sqlite', AgencyConfig(agents=(), tools=()), supervisor_agent=None)
    store.initialize()
    blocks = tmp_path / 'blocks.json'
    out = olive.daily('latmos', store, blocks=blocks, report=None,
                      scan=lambda: {'details_read': 0, 'gone': 0, 'stopped': None},
                      emlakjet_=lambda: {'cards_matched': 0, 'details_read': 0, 'gone': 0, 'stopped': 'emlakjet_http_403'},
                      hepsiemlak_=lambda: {},
                      enrich_=lambda: {'enriched': 0}, outlines_=lambda: {'fetched': 0}, sit=lambda: {'checked': 0},
                      read=lambda: {}, trees_=lambda: {}, nearby_=lambda: {}, road_=lambda o: {'checked': 0},
                      rank_=lambda: ([], None))
    assert out['emlakjet']['stopped'] == 'emlakjet_http_403'
    assert olive.channel_blocked(blocks)['emlakjet']['reason'] == 'emlakjet_http_403'
    assert 'sahibinden' not in olive.channel_blocked(blocks)

    # Second round skips emlakjet until resumed
    out2 = olive.daily('latmos', store, blocks=blocks, report=None,
                       scan=lambda: {}, emlakjet_=lambda: pytest.fail('should stay skipped'), hepsiemlak_=lambda: {},
                       enrich_=lambda: {'enriched': 0}, outlines_=lambda: {'fetched': 0}, sit=lambda: {'checked': 0},
                       read=lambda: {}, trees_=lambda: {}, nearby_=lambda: {}, road_=lambda o: {'checked': 0},
                       rank_=lambda: ([], None))
    assert out2['skipped']['emlakjet'] == 'channel_stop:emlakjet_http_403'
    assert 'Emlakjet kullanılmadı' in olive.report_text(out2)

    # Board collapses cross-site duplicate parcel into one row and attaches related portal under `also`
    db = regions.region_db(store.path)
    parcel = 'https://parselsorgu.tkgm.gov.tr/#ara/idari/1/101/5'
    score = json.dumps({'total': 70.0, 'known_max': 90, 'flags': [], 'penalties': [], 'unknown': [], 'parts': []})
    for lid, url, land_extra in (
        ('9000000010', 'https://www.sahibinden.com/ilan/x-9000000010/detay', {}),
        ('ej:90000001', 'https://www.emlakjet.com/ilan/ornek-90000001', {'photo_review': {'summary': 'İri ağaçlar'}}),
    ):
        db.execute('INSERT INTO region_listings(region, listing_id, town, card, land, score, score_at, gone) VALUES(?,?,?,?,?,?,?,0)',
                   ('latmos', lid, 'cine', json.dumps({'url': url, 'price_tl': 4_000_000.0, 'area_m2': 30_000.0}),
                    json.dumps({'parcel_url': parcel, 'parcel_key': '101/5', **land_extra}), score, 1.0))
    db.commit()
    board = olive.board('latmos', db=db)
    assert board['count'] == 1 and len(board['rows']) == 1
    primary = board['rows'][0]
    assert primary['id'] == '9000000010' and primary['source'] == 'sahibinden'
    assert primary['also'] == [{'id': 'ej:90000001', 'source': 'emlakjet', 'url': 'https://www.emlakjet.com/ilan/ornek-90000001', 'price_tl': 4_000_000.0}]
    assert primary['photo_review'] == {'summary': 'İri ağaçlar'}

    # dedupe_by_parcel + line formats (+Emlakjet, +Hepsiemlak) on one line
    deduped = olive.dedupe_by_parcel([
        {'listing_id': '9000000010', 'town': 'cine',
         'card': {'url': 'https://www.sahibinden.com/ilan/x-9000000010/detay', 'price_tl': 4_000_000.0, 'area_m2': 30_000.0},
         'land': {'parcel_url': parcel, 'parcel_key': '101/5'}, 'score': {'total': 70.0, 'flags': [], 'parts': []}},
        {'listing_id': 'ej:90000001', 'town': 'cine',
         'card': {'url': 'https://www.emlakjet.com/ilan/ornek-90000001', 'price_tl': 4_000_000.0, 'area_m2': 30_000.0},
         'land': {'parcel_url': parcel, 'parcel_key': '101/5'}, 'score': {'total': 68.0, 'flags': [], 'parts': []}},
        {'listing_id': 'he:90001-101', 'town': 'cine',
         'card': {'url': 'https://www.hepsiemlak.com/x/90001-101', 'price_tl': 4_000_000.0, 'area_m2': 30_000.0},
         'land': {'parcel_url': parcel.replace('/#ara/', '/ara/'), 'parcel_key': '101/5'}, 'score': {'total': 67.0, 'flags': [], 'parts': []}},
    ])
    assert len(deduped) == 1 and [a['source'] for a in deduped[0]['also']] == ['emlakjet', 'hepsiemlak']
    line = olive.line(1, deduped[0])
    assert 'Sahibinden https://www.sahibinden.com/ilan/x-9000000010/detay (+Emlakjet, +Hepsiemlak)' in line
