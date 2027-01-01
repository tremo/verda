"""Hepsiemlak read-only Chrome scanner for the olive-grove channel (agency/hepsiemlak.py). All data is synthetic."""
import json

import pytest

from verda.agency import hepsiemlak, olive, regions
from verda.agency.registry import AgencyConfig, ResourceBlocked
from verda.agency.store import AgencyStore


def _search_html(items, *, next_page=None):
    graph = {
        '@context': 'https://schema.org',
        '@graph': [
            {
                '@type': 'ItemList',
                'numberOfItems': len(items),
                'itemListElement': [{'@type': 'ListItem', 'position': i + 1, 'item': item} for i, item in enumerate(items)],
            }
        ],
    }
    link = f'<a href="https://www.hepsiemlak.com/cine-satilik/zeytinlik?page={next_page}">Sonraki</a>' if next_page else ''
    return f'<html><head><script type="application/ld+json">{json.dumps(graph, ensure_ascii=False)}</script></head><body>{link}</body></html>'


def _search_item(lid, *, title='Örnek Zeytinlik', price=4_500_000, area=35000, street='Örnek, Çine/Aydın'):
    url = f'https://www.hepsiemlak.com/aydin-cine-ornek-satilik/zeytinlik/{lid}'
    return {
        '@type': 'RealEstateListing',
        'name': title,
        'url': url,
        'about': {
            '@type': 'Place',
            'image': f'https://hecdn01.hemlak.com/mnresize/800/600/ds01/1/2/3/{lid}-photo.jpg',
            'address': {'@type': 'PostalAddress', 'addressCountry': 'TR', 'addressLocality': 'Aydın', 'streetAddress': street},
            'additionalProperty': [{'@type': 'PropertyValue', 'name': 'Net Alan', 'value': area, 'unitCode': 'MTK'}],
        },
        'offers': {'@type': 'Offer', 'price': price, 'priceCurrency': 'TRY'},
    }


def _detail_html(lid, *, ada_parsel='107 / 175', tapu='Müstakil Tapulu', area=35000, price=4_500_000, desc='500 kök memecik zeytin.'):
    url = f'https://www.hepsiemlak.com/aydin-cine-ornek-satilik/zeytinlik/{lid}'
    graph = {
        '@context': 'https://schema.org',
        '@graph': [
            {
                '@type': 'RealEstateListing',
                'url': url,
                'name': 'Örnek Zeytinlik',
                'about': {
                    '@type': 'Place',
                    'address': {'@type': 'PostalAddress', 'streetAddress': 'Örnek, Çine/Aydın'},
                    'image': [f'https://hecdn01.hemlak.com/mnresize/800/600/ds01/1/2/3/{lid}-photo.jpg'],
                    'additionalProperty': [{'@type': 'PropertyValue', 'name': 'Net Alan', 'value': area, 'unitCode': 'MTK'}],
                },
                'offers': {'@type': 'Offer', 'price': price, 'priceCurrency': 'TRY'},
            }
        ],
    }
    specs = (
        f'<table><tr><th><span class="txt-ellipsis">İlan no</span></th><td><span class="value-txt">{lid}</span></td></tr>'
        f'<tr><th><span class="txt-ellipsis">Metrekare</span></th><td><span class="value-txt">{area} m2</span></td></tr>'
        f'<tr><th><span class="txt-ellipsis">Tapu Durumu</span></th><td><span class="value-txt">{tapu}</span></td></tr>'
        f'<tr><th><span class="txt-ellipsis">Ada / Parsel No</span></th><td><span class="value-txt">{ada_parsel}</span></td></tr></table>'
    )
    body = f'{specs}<div class="ql-editor description-content"><p>{desc}</p></div>'
    return f'<html><head><script type="application/ld+json">{json.dumps(graph, ensure_ascii=False)}</script></head><body>{body}</body></html>'


def test_town_url_handles_ambiguous_slugs_and_pages():
    assert hepsiemlak.town_url('latmos', 'cine') == 'https://www.hepsiemlak.com/cine-satilik/zeytinlik'
    assert hepsiemlak.town_url('latmos', 'yenipazar') == 'https://www.hepsiemlak.com/aydin-yenipazar-satilik/zeytinlik'
    assert hepsiemlak.town_url('latmos', 'kosk', page=2) == 'https://www.hepsiemlak.com/aydin-kosk-satilik/zeytinlik?page=2'
    with pytest.raises(ValueError):
        hepsiemlak.town_url('latmos', 'datca')


def test_parse_search_filters_area_and_budget_and_detects_pagination():
    html = _search_html([
        _search_item('90001-101', price=4_000_000, area=25000),
        _search_item('90001-102', price=2_000_000, area=8500),       # too small
        _search_item('90001-103', price=12_000_000, area=40000),     # over budget
    ], next_page=2)
    parsed = hepsiemlak.parse_search(html, page=1, min_area_m2=20_000, max_price_tl=9_000_000)
    assert parsed['total_cards'] == 3 and parsed['has_more'] is True
    assert [c['listing_id'] for c in parsed['cards']] == ['he:90001-101']
    assert parsed['cards'][0]['area_m2'] == 25000.0 and parsed['cards'][0]['neighborhood'] == 'Örnek'


def test_parse_detail_splits_ada_parsel_and_extracts_deed_description_and_photos():
    url = 'https://www.hepsiemlak.com/aydin-cine-ornek-satilik/zeytinlik/90001-101'
    card = {'listing_id': 'he:90001-101', 'url': url, 'title': 'Örnek Zeytinlik',
            'price_tl': 4_500_000.0, 'area_m2': 35000.0, 'neighborhood': 'Örnek',
            'photos': ['https://hecdn01.hemlak.com/mnresize/800/600/ds01/1/2/3/90001-101-photo.jpg']}
    detail = hepsiemlak.parse_detail(_detail_html('90001-101'), card)
    assert detail['attributes']['ada no'] == '107' and detail['attributes']['parsel no'] == '175'
    assert detail['attributes']['tapu durumu'] == 'Müstakil Tapulu'
    assert detail['description'] == '500 kök memecik zeytin.'
    assert olive._parcel_args(detail, card) == {'neighborhood': 'Örnek', 'ada': '107', 'parsel': '175'}
    assert olive.photos_of({'card': card, 'detail': detail}) == [{
        'thumb': 'https://hecdn01.hemlak.com/mnresize/800/600/ds01/1/2/3/90001-101-photo.jpg',
        'full': 'https://hecdn01.hemlak.com/mnresize/800/600/ds01/1/2/3/90001-101-photo.jpg',
    }]


def test_scan_isolates_mark_gone_from_other_sites_and_stops_on_block(tmp_path):
    db = regions.region_db(tmp_path / 'agency.sqlite')
    regions.remember_cards(db, 'latmos', 'cine', [
        {'listing_id': '9000000099', 'title': 'Sahibinden', 'url': 'https://www.sahibinden.com/ilan/x-9000000099/detay', 'price_tl': 3e6, 'area_m2': 25000.0},
        {'listing_id': 'ej:90000009', 'title': 'Emlakjet', 'url': 'https://www.emlakjet.com/ilan/x-90000009', 'price_tl': 3e6, 'area_m2': 25000.0},
        {'listing_id': 'he:90001-999', 'title': 'Eski Hepsiemlak', 'url': 'https://www.hepsiemlak.com/x/90001-999', 'price_tl': 3e6, 'area_m2': 25000.0},
    ], now=1.0)
    pages = {
        'https://www.hepsiemlak.com/cine-satilik/zeytinlik': _search_html([_search_item('90001-101')]),
        'https://www.hepsiemlak.com/aydin-cine-ornek-satilik/zeytinlik/90001-101': _detail_html('90001-101'),
    }
    res = hepsiemlak.scan('latmos', db=db, fetch=lambda u: pages[u], sleep=lambda s: None, towns=['cine'], include_land=False)
    assert res['stopped'] is None and res['cards_matched'] == 1 and res['details_read'] == 1 and res['gone'] == 1
    assert db.execute("SELECT gone FROM region_listings WHERE listing_id='9000000099'").fetchone()[0] == 0
    assert db.execute("SELECT gone FROM region_listings WHERE listing_id='ej:90000009'").fetchone()[0] == 0
    assert db.execute("SELECT gone FROM region_listings WHERE listing_id='he:90001-999'").fetchone()[0] == 1
    assert db.execute("SELECT gone FROM region_listings WHERE listing_id='he:90001-101'").fetchone()[0] == 0

    # Block stops immediately without asking a second town
    asked = []
    def blocked(url):
        asked.append(url)
        raise ResourceBlocked('hepsiemlak_http_403')
    stopped = hepsiemlak.scan('latmos', db=db, fetch=blocked, sleep=lambda s: None, towns=['cine', 'soke'])
    assert stopped['stopped'] == 'hepsiemlak_http_403' and len(asked) == 1


def test_daily_stops_only_hepsiemlak_and_line_and_board_format_source(tmp_path, monkeypatch):
    lease = olive.tkgm_lease
    monkeypatch.setattr(olive, 'tkgm_lease', lambda store: lease(store, gap=0))
    store = AgencyStore(tmp_path / 'agency.sqlite', AgencyConfig(agents=(), tools=()), supervisor_agent=None)
    store.initialize()
    blocks = tmp_path / 'blocks.json'
    out = olive.daily('latmos', store, blocks=blocks, report=None,
                      scan=lambda: {}, emlakjet_=lambda: {},
                      hepsiemlak_=lambda: {'cards_matched': 0, 'details_read': 0, 'gone': 0, 'stopped': 'hepsiemlak_captcha'},
                      enrich_=lambda: {'enriched': 0}, outlines_=lambda: {'fetched': 0}, sit=lambda: {'checked': 0},
                      read=lambda: {}, trees_=lambda: {}, nearby_=lambda: {}, road_=lambda o: {'checked': 0},
                      rank_=lambda: ([], None))
    assert out['hepsiemlak']['stopped'] == 'hepsiemlak_captcha'
    assert olive.channel_blocked(blocks)['hepsiemlak']['reason'] == 'hepsiemlak_captcha'
    out2 = olive.daily('latmos', store, blocks=blocks, report=None,
                       scan=lambda: {}, emlakjet_=lambda: {},
                       hepsiemlak_=lambda: pytest.fail('should stay skipped'),
                       enrich_=lambda: {'enriched': 0}, outlines_=lambda: {'fetched': 0}, sit=lambda: {'checked': 0},
                       read=lambda: {}, trees_=lambda: {}, nearby_=lambda: {}, road_=lambda o: {'checked': 0},
                       rank_=lambda: ([], None))
    assert out2['skipped']['hepsiemlak'] == 'channel_stop:hepsiemlak_captcha'
    assert 'Hepsiemlak kullanılmadı' in olive.report_text(out2)

    url = 'https://www.hepsiemlak.com/aydin-cine-ornek-satilik/zeytinlik/90001-101'
    line = olive.line(1, {'listing_id': 'he:90001-101', 'town': 'cine',
                          'card': {'url': url, 'price_tl': 4_000_000.0, 'area_m2': 30_000.0},
                          'land': {'parcel_url': 'https://parselsorgu.tkgm.gov.tr/#ara/idari/1/107/175', 'parcel_key': '107/175'},
                          'score': {'total': 70.0, 'flags': [], 'parts': []}})
    assert f'Hepsiemlak {url}' in line
