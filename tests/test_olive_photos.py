"""Listing photo vision review and description/photo ada-parsel fallback (agency/photos.py, agency/olive.py). All data is synthetic."""
import io
import json
from types import SimpleNamespace

from PIL import Image

from verda.agency import olive, olive_photos as photos, regions
from verda.providers import ProviderError


def _jpeg_bytes(color=(40, 120, 40), size=(64, 64)):
    buf = io.BytesIO()
    Image.new('RGB', size, color).save(buf, 'JPEG')
    return buf.getvalue()


def test_select_photos_keeps_first_last_and_spreads_evenly():
    gallery = [{'full': f'https://imaj.emlakjet.com/listing/90000001/p{i}.jpg'} for i in range(10)]
    picked = photos.select_photos(gallery, limit=4)
    assert len(picked) == 4 and picked[0].endswith('p0.jpg') and picked[-1].endswith('p9.jpg')
    assert photos._referer_for('https://imaj.emlakjet.com/listing/1/a.jpg') == 'https://www.emlakjet.com/'
    assert photos._referer_for('https://hecdn01.hemlak.com/ds01/a.jpg') == 'https://www.hepsiemlak.com/'


def test_read_texts_works_before_enrich_extracts_parcel_and_enrich_uses_it(tmp_path):
    db = regions.region_db(tmp_path / 'agency.sqlite')
    card = {'listing_id': 'ej:90000001', 'url': 'https://www.emlakjet.com/ilan/ornek-90000001', 'price_tl': 3_000_000.0, 'area_m2': 25_000.0}
    detail = {'title': 'Örnek zeytinlik', 'neighborhood': 'Örnek Mh.', 'description': '101 ada 8 parsel, 400 kök memecik.', 'attributes': {}}
    db.execute('INSERT INTO region_listings(region, listing_id, town, card, detail, first_seen, detail_at) VALUES(?,?,?,?,?,?,?)',
               ('latmos', 'ej:90000001', 'cine', json.dumps(card), json.dumps(detail), 1.0, 2.0))
    db.commit()

    class Provider:
        def generate(self, **kw):
            out = olive.SellerText(
                trees={'count': 400, 'quote': '400 kök memecik'},
                variety={'value': 'Memecik', 'quote': 'memecik'},
                road={'value': None, 'quote': None},
                water={'value': None, 'quote': None},
                parcel={'ada': '101', 'parsel': '8', 'quote': '101 ada 8 parsel'},
            )
            return SimpleNamespace(output=out)

    assert olive.read_texts('latmos', db=db, provider=Provider(), source='emlakjet') == {'read': 1, 'failed': []}
    row = db.execute("SELECT land, land_at FROM region_listings WHERE listing_id='ej:90000001'").fetchone()
    assert row['land_at'] is None                                # enrich has not run yet
    land = json.loads(row['land'])
    assert land['said']['parcel'] == {'ada': '101', 'parsel': '8', 'quote': '101 ada 8 parsel'}

    # enrich picks up the row even though land is non-null (land_at IS NULL), uses description parcel, and preserves said
    asked = []
    class Client:
        def lookup(self, args):
            asked.append(args)
            return {'found': True, 'parcel_key': '101/8', 'parcel_url': 'https://parselsorgu.tkgm.gov.tr/#ara/idari/1/101/8',
                    'official_area_m2': 25_000, 'property_type': 'Zeytinlik', 'geometry': {'ring': [[27.5, 37.5], [27.51, 37.5], [27.51, 37.51], [27.5, 37.5]]}}
    res = olive.enrich('latmos', db=db, client_for=lambda p, d: Client(), terrain=lambda r: {'elevation_m': 300, 'slope_pct': 10})
    assert res == {'enriched': 1, 'waiting': 0, 'stopped': None}
    assert asked == [{'neighborhood': 'Örnek Mh.', 'parcel_key': '101/8'}]
    enriched = json.loads(db.execute("SELECT land FROM region_listings WHERE listing_id='ej:90000001'").fetchone()[0])
    assert enriched['parcel_from'] == 'description' and enriched['said']['trees']['count'] == 400


def test_photo_review_inspects_images_and_unlocks_no_parcel_enrich(tmp_path):
    db = regions.region_db(tmp_path / 'agency.sqlite')
    card = {'listing_id': 'ej:90000002', 'url': 'https://www.emlakjet.com/ilan/ornek-90000002', 'price_tl': 4_000_000.0, 'area_m2': 30_000.0}
    detail = {'title': 'Örnek zeytinlik', 'neighborhood': 'Örnek Mh.', 'description': 'Bakımlı zeytinlik.', 'attributes': {},
              'photos': ['https://imaj.emlakjet.com/listing/90000002/p1.jpg', 'https://imaj.emlakjet.com/listing/90000002/p2.jpg']}
    # Already ran enrich earlier and got no_parcel
    db.execute('INSERT INTO region_listings(region, listing_id, town, card, detail, land, first_seen, detail_at, land_at) VALUES(?,?,?,?,?,?,?,?,?)',
               ('latmos', 'ej:90000002', 'soke', json.dumps(card), json.dumps(detail), json.dumps({'tkgm': 'no_parcel'}), 1.0, 2.0, 3.0))
    db.commit()

    seen_images = []
    class Provider:
        def generate(self, *, images=None, **kw):
            seen_images.append(len(images or []))
            assert all(p.is_file() for p in images)
            out = photos.PhotoReview(
                tree_age='yetişkin',
                tree_health='Bakımlı ve budanmış gövdeler',
                terrain_notes='Hafif eğimli, toprak yol kenarı',
                has_map_screenshot=True,
                parcel={'ada': '104', 'parsel': '12', 'source': 'TKGM ekran görüntüsü'},
                summary='Yetişkin bakımlı zeytin ağaçları ve TKGM parsel görüntüsü var.',
            )
            return SimpleNamespace(output=out)

    got = photos.run('latmos', db=db, provider=Provider(), fetch=lambda u: _jpeg_bytes(), source='emlakjet')
    assert got == {'reviewed': 1, 'parcels_found': 1, 'skipped': 0, 'failed': []} and seen_images == [2]
    land = json.loads(db.execute("SELECT land FROM region_listings WHERE listing_id='ej:90000002'").fetchone()[0])
    assert land['photo_review']['parcel'] == {'ada': '104', 'parsel': '12', 'source': 'TKGM ekran görüntüsü'}

    # enrich now re-picks this no_parcel row because photo_review found ada/parsel
    asked = []
    class Client:
        def lookup(self, args):
            asked.append(args)
            return {'found': True, 'parcel_key': '104/12', 'parcel_url': 'https://parselsorgu.tkgm.gov.tr/#ara/idari/2/104/12',
                    'official_area_m2': 30_000, 'property_type': 'Zeytinlik', 'geometry': {'ring': [[27.4, 37.6], [27.41, 37.6], [27.41, 37.61], [27.4, 37.6]]}}
    res = olive.enrich('latmos', db=db, client_for=lambda p, d: Client(), terrain=lambda r: {'elevation_m': 280, 'slope_pct': 12})
    assert res == {'enriched': 1, 'waiting': 0, 'stopped': None} and asked == [{'neighborhood': 'Örnek Mh.', 'parcel_key': '104/12'}]
    final_land = json.loads(db.execute("SELECT land FROM region_listings WHERE listing_id='ej:90000002'").fetchone()[0])
    assert final_land['parcel_from'] == 'photo_screenshot' and final_land['photo_review']['tree_age'] == 'yetişkin'


def test_photo_review_schema_is_strict_and_stops_after_three_errors(tmp_path):
    schema = photos.PhotoReview.model_json_schema()
    assert schema['additionalProperties'] is False
    assert set(schema['$defs']['_PhotoParcel']['required']) == {'ada', 'parsel', 'source'}

    db = regions.region_db(tmp_path / 'agency.sqlite')
    for i in range(5):
        detail = {'title': 'x', 'description': 'y', 'photos': [f'https://imaj.emlakjet.com/listing/9000001{i}/p1.jpg']}
        db.execute('INSERT INTO region_listings(region, listing_id, town, card, detail, first_seen) VALUES(?,?,?,?,?,?)',
                   ('latmos', f'ej:9000001{i}', 'cine', '{}', json.dumps(detail), float(i)))
    db.commit()

    class Failing:
        def generate(self, **kw):
            raise ProviderError('codex_exit_1')

    res = photos.run('latmos', db=db, provider=Failing(), fetch=lambda u: _jpeg_bytes())
    assert len(res['failed']) == 3 and res['reviewed'] == 0
