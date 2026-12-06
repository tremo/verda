"""The dashboard's Zeytinlik tab: the olive channel's stored scores, read only. All data is synthetic."""
import json

from verda.agency import olive, regions
from verda.publish import projection


def _db(tmp_path):
    db = regions.region_db(tmp_path / 'regions.sqlite')
    score = lambda total, **extra: json.dumps({'total': total, 'known_max': 80, 'flags': [{'tone': 'bad', 'text': 'x: -20'}], 'penalties': [],
                                               'unknown': ['su'], 'parts': [{'group': 'product', 'key': 'gi', 'label': 'coğrafi işaret', 'max': 3,
                                                                             'points': 3.0, 'value': 'Örnek PDO'}], **extra})
    rows = [('9000000001', 'milas', {'price_tl': 2_000_000.0, 'area_m2': 20000.0, 'neighborhood': 'Köy\nÖrnek Mh.'},
             {'parcel_url': 'https://parselsorgu.tkgm.gov.tr/#ara/idari/1/12/34', 'official_area_m2': 25000.0}, score(60), 0),
            ('9000000002', 'cine', {'price_tl': 1_000_000.0, 'area_m2': 30000.0}, {'parcel_key': '5/6'}, score(75), 0),
            ('9000000003', 'cine', {}, {}, score(90, excluded=True), 0),              # 1st degree sit: off the list
            ('9000000004', 'cine', {}, {}, score(95), 1)]                             # gone
    for lid, town, card, land, s, gone in rows:
        db.execute('INSERT INTO listings(region, listing_id, town, card, land, score, score_at, gone) VALUES(?,?,?,?,?,?,?,?)',
                   ('latmos', lid, town, json.dumps(card), json.dumps(land), s, 1.0, gone))
    db.execute("INSERT INTO scans VALUES('s1', 'latmos', 1.0, 2.0, '{}')")
    db.commit()
    return db


def test_the_board_lists_live_scored_listings_best_first_with_their_links(tmp_path):
    got = olive.board('latmos', db=_db(tmp_path))
    assert [r['id'] for r in got['rows']] == ['9000000002', '9000000001'] and got['count'] == 2 and got['lastScanAt'] == 2.0
    second = got['rows'][1]
    assert second['parcel'] == '12/34' and second['town'] == 'Milas' and second['place'] == 'Örnek'
    assert second['area_m2'] == 20000.0 and second['area_warning'] and second['per_m2'] == 100
    assert second['gi'] == 'Örnek PDO' and second['sahibinden'] == 'https://www.sahibinden.com/9000000001' and second['tkgm'].endswith('/12/34')


def test_the_publisher_reads_the_olive_store_without_writing_it(tmp_path):
    _db(tmp_path).close()
    path = tmp_path / 'regions.sqlite'
    before = path.stat().st_mtime_ns
    assert projection.olive_board(path=path)['count'] == 2
    assert path.stat().st_mtime_ns == before
    assert projection.olive_board(path=tmp_path / 'missing.sqlite')['rows'] == []
