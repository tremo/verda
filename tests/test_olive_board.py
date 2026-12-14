"""The dashboard's Zeytinlik tab: the olive channel's stored scores, read only. All data is synthetic."""
import json

from verda.agency import olive, regions
from verda.publish import projection


def _db(tmp_path, path=None):
    db = regions.region_db(path or tmp_path / 'regions.sqlite')
    score = lambda total, **extra: json.dumps({'total': total, 'known_max': 80, 'flags': [{'tone': 'bad', 'text': 'x: -20'}], 'penalties': [],
                                               'unknown': ['su'], 'parts': [{'group': 'product', 'key': 'gi', 'label': 'coğrafi işaret', 'max': 3,
                                                                             'points': 3.0, 'value': 'Örnek PDO'}], **extra})
    rows = [('9000000001', 'milas', {'price_tl': 2_000_000.0, 'area_m2': 20000.0, 'neighborhood': 'Köy\nÖrnek Mh.'},
             {'parcel_url': 'https://parselsorgu.tkgm.gov.tr/#ara/idari/1/12/34', 'official_area_m2': 25000.0}, score(60), 0),
            ('9000000002', 'cine', {'price_tl': 1_000_000.0, 'area_m2': 30000.0}, {'parcel_key': '5/6'}, score(75), 0),
            ('9000000003', 'cine', {}, {}, score(90, excluded=True), 0),              # 1st degree sit: off the list
            ('9000000004', 'cine', {}, {}, score(95), 1)]                             # gone
    for lid, town, card, land, s, gone in rows:
        db.execute('INSERT INTO region_listings(region, listing_id, town, card, land, score, score_at, gone) VALUES(?,?,?,?,?,?,?,?)',
                   ('latmos', lid, town, json.dumps(card), json.dumps(land), s, 1.0, gone))
    db.execute("INSERT INTO region_scans VALUES('s1', 'latmos', 1.0, 2.0, '{}')")
    db.commit()
    return db


def test_the_board_lists_live_scored_listings_best_first_with_their_links(tmp_path):
    got = olive.board('latmos', db=_db(tmp_path))
    assert [r['id'] for r in got['rows']] == ['9000000002', '9000000001'] and got['count'] == 2 and got['lastScanAt'] == 2.0
    second = got['rows'][1]
    assert second['parcel'] == '12/34' and second['town'] == 'Milas' and second['place'] == 'Örnek'
    assert second['area_m2'] == 20000.0 and second['area_warning'] and second['per_m2'] == 100
    assert second['gi'] == 'Örnek PDO' and second['sahibinden'] == 'https://www.sahibinden.com/9000000001' and second['tkgm'].endswith('/12/34')


def _agency(tmp_path):
    from verda.agency.registry import AgencyConfig
    from verda.agency.store import AgencyStore
    store = AgencyStore(tmp_path / 'agency.sqlite', AgencyConfig.load(None), supervisor_agent=None)
    store.initialize()
    return store


def test_the_publisher_reads_the_region_tables_through_a_read_that_cannot_write(tmp_path):
    store = _agency(tmp_path)
    assert projection.olive_board(store)['rows'] == []                   # no region round yet: an empty board, not an error
    _db(tmp_path, store.path).close()
    assert projection.olive_board(store)['count'] == 2


def test_the_old_region_file_is_moved_into_the_agency_store_once_and_kept(tmp_path):
    old = _db(tmp_path)                                                   # tmp_path/regions.sqlite, the old layout
    old.execute("ALTER TABLE region_listings RENAME TO listings")
    old.execute("ALTER TABLE region_scans RENAME TO scans")
    old.close()
    store = _agency(tmp_path)
    db = regions.region_db(store.path)
    assert db.execute('SELECT count(*) FROM region_listings').fetchone()[0] == 4 and db.execute('SELECT count(*) FROM region_scans').fetchone()[0] == 1
    assert not (tmp_path / 'regions.sqlite').exists() and (tmp_path / 'regions.sqlite.moved').exists()
    regions.region_db(store.path)                                         # a second open copies nothing again
    assert db.execute('SELECT count(*) FROM region_listings').fetchone()[0] == 4


def test_photos_keep_one_entry_per_picture_and_only_the_sites_photo_host():
    base = 'https://i0.shbdn.com/photos/00/00/01/'
    row = {'detail': {'photos': [base + 'x5_9000000001aaa.avif', base + 'x5_9000000001aaa.jpg', base + 'x5_9000000001bbb.jpg',
                                 base + 'thmb_9000000001aaa.avif', 'https://elsewhere.example/x5_1.jpg']}}
    assert olive.photos_of(row) == [{'thumb': base + 'thmb_9000000001aaa.avif', 'full': base + 'x5_9000000001aaa.jpg'},
                                    {'thumb': base + 'x5_9000000001bbb.jpg', 'full': base + 'x5_9000000001bbb.jpg'}]


def test_the_owners_decision_shows_on_the_board_and_ele_keeps_a_listing_out_of_the_report(tmp_path):
    db = _db(tmp_path)
    assert regions.set_decision(db, 'latmos', '9000000002', 'excluded', 't1', 5.0)
    assert not regions.set_decision(db, 'latmos', '9000000002', 'excluded', 't1', 6.0)           # the same word twice changes nothing
    regions.set_decision(db, 'latmos', '9000000001', 'shortlist', 't1', 5.0)
    db.commit()
    got = {r['id']: r['decision'] for r in olive.board('latmos', db=db)['rows']}
    assert got == {'9000000002': 'excluded', '9000000001': 'shortlist'}          # the board keeps it, so "Elediklerin" can take it back
    db.execute("UPDATE region_listings SET card=? WHERE listing_id='9000000001'", (json.dumps({'price_tl': 2_000_000.0, 'area_m2': 25000.0}),))   # whole parcel: not a share
    out, _ = olive.rank('latmos', db=db, crit=olive.criteria(), climate=lambda *a, **k: None)
    assert '9000000002' not in [r['listing_id'] for r in out] and '9000000001' in [r['listing_id'] for r in out]      # rank scores again
    assert regions.set_decision(db, 'latmos', '9000000002', '', 't2', 7.0) and regions.decisions(db, 'latmos') == {'9000000001': 'shortlist'}


def test_dashboard_decisions_on_olive_listings_go_to_the_olive_store_never_to_datcas_facts(tmp_path):
    from verda.publish import feedback
    _db(tmp_path).close()
    docs = [('9000000001', {'decision': 'excluded', 'updatedAt': '2026-12-06T10:00:00Z'}), ('1100000001', {'decision': 'excluded', 'updatedAt': 'x'})]
    datca, counts = feedback._split_regional(docs, 1.0, path=tmp_path / 'regions.sqlite')
    assert [i for i, _ in datca] == ['1100000001'] and counts == {'region_decisions_applied': 1}
    assert regions.decisions(regions.region_db(tmp_path / 'regions.sqlite'), 'latmos') == {'9000000001': 'excluded'}
    assert feedback._split_regional(docs, 2.0, path=tmp_path / 'regions.sqlite')[1] == {'region_decisions_applied': 0}
    assert feedback._split_regional(docs, 2.0, path=tmp_path / 'none.sqlite') == (docs, {})
