"""Tree crowns counted from the air inside a parcel outline. All pictures and listings are synthetic; no tile is fetched."""
import io
import json

import pytest

np = pytest.importorskip('numpy')
Image = pytest.importorskip('PIL.Image')

from verda.agency import olive, regions, trees


def _grove(n_side=6, size=256, spacing=36, radius=6):
    """Dry, light ground with n_side² dark green crowns in rows."""
    img = np.full((size, size, 3), (190, 175, 140), dtype=np.float32)
    yy, xx = np.mgrid[0:size, 0:size]
    start = (size - spacing * (n_side - 1)) // 2
    for i in range(n_side):
        for j in range(n_side):
            cy, cx = start + i * spacing, start + j * spacing
            img[(yy - cy) ** 2 + (xx - cx) ** 2 <= radius * radius] = (60, 85, 45)
    return img


def _tile_of(img):
    def get(z, x, y):
        out = io.BytesIO()
        Image.fromarray(img.astype('uint8')).save(out, 'JPEG', quality=95)
        return out.getvalue()
    return get


def test_each_crown_in_a_grove_gets_one_dot_and_bare_ground_none():
    mpp = 0.47
    img = _grove()
    inside = np.ones(img.shape[:2], dtype=bool)
    found, share = trees.crowns(img, inside, mpp)
    assert len(found) == 36 and all(a >= trees.LARGE_CROWN_M2 for _, _, a in found)
    assert 0.05 < share < 0.3
    field = np.full((256, 256, 3), (110, 150, 80), dtype=np.float32)       # a sown field: green, but no crown darker than the ground
    assert trees.crowns(field, inside, mpp) == ([], 0.0)


def test_a_grey_shadow_on_rock_is_not_a_crown():
    img = _grove()
    img[img[..., 1] == 85] = (70, 70, 80)                                    # the same dark patches, but grey-blue: rock shadows
    found, _ = trees.crowns(img, np.ones(img.shape[:2], dtype=bool), 0.47)
    assert found == []


def test_only_crowns_inside_the_outline_are_counted():
    img = _grove()
    inside = trees._inside(img.shape[:2], [(0, 0), (128, 0), (128, 256), (0, 256)])
    found, _ = trees.crowns(img, inside, 0.47)
    assert len(found) == 18 and all(x < 128 for x, _, _ in found)


def test_the_comparison_reads_the_satellite_count_against_the_seller_and_the_deed():
    assert trees.compare(399, 700, None) == 'İlanda 700 ağaç: uydudan görünen daha az (oran 0.6).'
    assert trees.compare(300, 320, 1000) == 'İlanda 320 ağaç: uyumlu (oran 0.9); Tapuda 1000 ağaç: uydudan görünen çok daha az (oran 0.3).'
    assert trees.compare(50, None, None).startswith('İlanda ve tapuda ağaç sayısı yok')


def test_notes_name_a_share_sale_young_trees_and_a_bare_parcel():
    sat = {'large': 100, 'all': 120, 'canopy': 0.02}
    text = trees.notes(sat, 'İÇERİSİNDE 1080 ADET 5 YAŞINDA ZEYTİN AĞACI', 40000.0, sale_m2=20000.0)
    assert 'Satış hisseli' in text and '~50 iri taç' in text and 'genç' in text and 'çok az ağaç örtüsü' in text


def _store(tmp_path):
    from verda.agency.registry import AgencyConfig
    from verda.agency.store import AgencyStore
    store = AgencyStore(tmp_path / 'agency.sqlite', AgencyConfig(agents=(), tools=()), supervisor_agent=None)
    store.initialize()
    return store


def test_run_keeps_the_count_and_the_dotted_picture_and_the_board_shows_them(tmp_path):
    store = _store(tmp_path)
    db = regions.region_db(store.path)
    ring = [[27.0, 37.0], [27.001, 37.0], [27.001, 37.001], [27.0, 37.001]]
    land = {'tkgm': 'found', 'ring': ring, 'official_area_m2': 9000.0, 'property_type': '40 Ağaçlı Zeytinlik',
            'said': {'trees': {'count': 60, 'quote': '60 zeytin'}}}
    db.execute('INSERT INTO region_listings(region, listing_id, town, card, land, score, score_at) VALUES(?,?,?,?,?,?,?)',
               ('latmos', '9000000001', 'milas', json.dumps({'title': 'Örnek zeytinlik', 'area_m2': 9000.0}), json.dumps(land),
                json.dumps({'total': 50, 'parts': [], 'flags': []}), 1.0))
    db.execute('INSERT INTO region_listings(region, listing_id, town, land) VALUES(?,?,?,?)', ('latmos', '9000000002', 'milas', json.dumps({'tkgm': 'found'})))
    img = _grove()
    out = trees.run('latmos', store, db=db, count_=lambda r, title: trees.count(r, title=title, get_tile=_tile_of(img)),
                    when=lambda lat, lon: '2025-05-23', now=lambda: 5.0)
    assert out['counted'] == 1 and out['skipped'] == [('9000000002', 'no_outline')] and out['stopped'] is None
    sat = json.loads(db.execute("SELECT land FROM region_listings WHERE listing_id='9000000001'").fetchone()[0])['trees_sat']
    assert sat['large'] > 0 and sat['date'] == '2025-05-23' and sat['said'] == 60 and sat['deed'] == 40 and 'İlanda 60' in sat['compare']
    with store.transaction() as con:
        mime, path = store.assets.read(con, sat['asset'])
    assert mime == 'image/jpeg' and path.read_bytes()[:2] == b'\xff\xd8'
    trees.set_review('latmos', '9000000001', 'Düzenli sıralar: dikili bahçe.', db=db, now=lambda: 6.0)
    assert trees.run('latmos', store, db=db, count_=lambda r, title: pytest.fail('counted twice'))['counted'] == 0     # counted once
    row = olive.board('latmos', db=db)['rows'][0]
    assert row['sat']['large'] == sat['large'] and row['sat']['review'] == 'Düzenli sıralar: dikili bahçe.' and row['sat']['asset'] == sat['asset']


def test_esri_saying_stop_ends_the_step_and_the_round_records_it(tmp_path):
    import urllib.error
    store = _store(tmp_path)
    db = regions.region_db(store.path)
    db.execute('INSERT INTO region_listings(region, listing_id, town, land) VALUES(?,?,?,?)',
               ('latmos', '9000000001', 'milas', json.dumps({'tkgm': 'found', 'ring': [[27, 37], [27.001, 37], [27.001, 37.001]]})))
    def refuse(ring, title):
        raise urllib.error.HTTPError('u', 429, 'slow down', {}, None)
    assert trees.run('latmos', store, db=db, count_=refuse)['stopped'] == 'esri_http_429'
    blocks = tmp_path / 'blocks.json'
    with store.transaction() as con:                                         # TKGM stopped on Datça's side: its steps are skipped, no lease waits
        con.execute("INSERT INTO resources(key, halted) VALUES('tkgm', 'test')")
    out = olive.daily('latmos', store, blocks=blocks, report=None, scan=lambda: {}, emlakjet_=lambda: {}, hepsiemlak_=lambda: {}, enrich_=lambda: {}, outlines_=lambda: {}, sit=lambda: {'checked': 0},
                      read=lambda: {}, trees_=lambda: {'counted': 0, 'stopped': 'esri_http_429'}, rank_=lambda: ([], None), road_=lambda o: {})
    assert out['trees']['stopped'] == 'esri_http_429' and olive.channel_blocked(blocks)['esri']['reason'] == 'esri_http_429'
    out = olive.daily('latmos', store, blocks=blocks, report=None, scan=lambda: {}, emlakjet_=lambda: {}, hepsiemlak_=lambda: {}, enrich_=lambda: {}, outlines_=lambda: {}, sit=lambda: {'checked': 0},
                      read=lambda: {}, trees_=lambda: pytest.fail('asked again'), rank_=lambda: ([], None), road_=lambda o: {})
    assert out['skipped']['esri'] == 'channel_stop:esri_http_429'


def test_the_publisher_sends_each_dotted_picture_once_with_the_olive_board(tmp_path):
    from verda.publish import sync
    store = _store(tmp_path)
    with store.transaction() as con:
        saved = store.assets.save(con, listing_ref='latmos:9000000001', mode='local', observation_id=None, source_url='https://x', position=900,
                                  data=b'\xff\xd8\xff' + b'0' * 100, kind='trees')

    class Fire:
        def name(self, collection, doc_id):
            return f'{collection}/{doc_id}'
    docs = [('meta', 'olive', {'rows': [{'id': '9000000001', 'sat': {'asset': saved['id']}}, {'id': '9000000002', 'sat': None}]})]
    got = sync.asset_writes(store, Fire(), docs, {})
    assert [k for k, _ in got] == [f'evidenceAssets/{saved["id"]}']
    assert sync.asset_writes(store, Fire(), docs, {f'evidenceAssets/{saved["id"]}': 'x'}) == []
