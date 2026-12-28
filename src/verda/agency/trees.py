"""Tree crowns counted from the air inside a parcel's TKGM outline, set beside the seller's and the deed's count (owner, 14 Dec 2026).

The picture is Esri World Imagery (the same tiles any map viewer shows; Google's imagery is never fetched by a program, its terms forbid it).
A crown is a patch darker than the dry ground around it and not grey like a rock's shadow; each crown gets a dot on a copy of the picture,
so the owner can see what was counted. The count is an estimate: olive, wild olive, oak and maki look alike from above, small or young trees
and crowns that touch are missed or merged. It never replaces a walk through the grove, and it gives no points on its own.
"""
import io
import json
import math
import time
import urllib.parse
import urllib.request
from pathlib import Path

TILE_URL = 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}'
SOURCE = 'Esri World Imagery (Esri, Vantor, Earthstar Geographics)'
ZOOM = 18                          # ~0.47 m a pixel at 37-38°N; 19 has no picture in most of rural Aydın/Muğla
TILE = 256
USER_AGENT = 'verda-research'
TILE_GAP = 0.15                    # seconds between tile requests: a few dozen tiles a parcel, never a burst
CACHE = Path(__file__).resolve().parents[3] / '.local' / 'olive-sat' / 'tiles'
DONUM = 1000.0
METHOD = 'crowns-v2'

# What a crown is, in metres; turned into pixels by the picture's own scale.
MIN_CROWN_M = 2.4                  # nearer than this, two dark peaks are one crown
LARGE_CROWN_M2 = 12.0              # a crown at least this big is a grown tree (olive crowns of a bearing tree: ~12-40 m²)
SOLID_M = 1.0                      # half-width of the square a crown must fill dark (a 2 m crown at least)
LEAF_MARGIN = 6.0                  # green over blue in 0-255 steps: leaves; a shadow on rock or asphalt is grey or blue
SEED_RATIO = 0.88                  # first guess of what is not ground: darker than 88% of the neighbourhood's mean
DARK_SHARE = 0.25                  # a crown is at least 25% darker than the open ground around it
MIN_STEP = 15.0                    # ... and at least this many 0-255 steps darker (a faint, flat picture has no crowns to find)
GROUND_M = 14.0                    # the ground a crown is compared with: the mean of this neighbourhood


def lonlat_to_px(lon, lat, z=ZOOM):
    n = TILE * 2 ** z
    x = (lon + 180.0) / 360.0 * n
    s = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n
    return x, y


def metres_per_px(lat, z=ZOOM):
    return 156543.03392 * math.cos(math.radians(lat)) / 2 ** z


def _get(url, timeout=30):
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as answer:
        return answer.read()


def tile(z, x, y, *, fetch=_get, cache=CACHE, sleep=time.sleep):
    """One picture tile, from the disk when it was fetched before. -> JPEG bytes."""
    path = Path(cache) / str(z) / str(x) / f'{y}.jpg'
    if path.is_file():
        return path.read_bytes()
    data = fetch(TILE_URL.format(z=z, x=x, y=y))
    if not data.startswith(b'\xff\xd8'):
        raise ValueError('esri_tile_not_jpeg')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    sleep(TILE_GAP)
    return data


def picture(ring, *, margin_m=25.0, z=ZOOM, get_tile=tile):
    """The picture around a parcel. -> (RGB array, ring in picture pixels, metres a pixel)."""
    import numpy as np
    from PIL import Image
    lat = sum(p[1] for p in ring) / len(ring)
    mpp = metres_per_px(lat, z)
    pts = [lonlat_to_px(lon, la, z) for lon, la in ring]
    pad = margin_m / mpp
    x0, y0 = min(p[0] for p in pts) - pad, min(p[1] for p in pts) - pad
    x1, y1 = max(p[0] for p in pts) + pad, max(p[1] for p in pts) + pad
    tx0, ty0, tx1, ty1 = int(x0 // TILE), int(y0 // TILE), int(x1 // TILE), int(y1 // TILE)
    if (tx1 - tx0 + 1) * (ty1 - ty0 + 1) > 400:
        raise ValueError('parcel_too_large_for_picture')
    canvas = Image.new('RGB', ((tx1 - tx0 + 1) * TILE, (ty1 - ty0 + 1) * TILE))
    for tx in range(tx0, tx1 + 1):
        for ty in range(ty0, ty1 + 1):
            canvas.paste(Image.open(io.BytesIO(get_tile(z, tx, ty))).convert('RGB'), ((tx - tx0) * TILE, (ty - ty0) * TILE))
    ox, oy = tx0 * TILE, ty0 * TILE
    crop = (int(x0 - ox), int(y0 - oy), int(x1 - ox) + 1, int(y1 - oy) + 1)
    image = np.asarray(canvas.crop(crop), dtype=np.float32)
    local = [(p[0] - ox - crop[0], p[1] - oy - crop[1]) for p in pts]
    return image, local, mpp


def _box(a, r):
    """Mean over a (2r+1)² square, edges repeated; an integral image keeps it fast for any r."""
    import numpy as np
    r = max(1, int(r))
    p = np.pad(a, r + 1, mode='edge')
    c = p.cumsum(0).cumsum(1)
    k = 2 * r + 1
    s = c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]
    return s[:a.shape[0], :a.shape[1]] / (k * k)


def _inside(shape, ring):
    """Pixels inside the outline (even-odd rule)."""
    import numpy as np
    h, w = shape
    ys, xs = np.mgrid[0:h, 0:w]
    xs, ys = xs + 0.5, ys + 0.5
    inside = np.zeros(shape, dtype=bool)
    n = len(ring)
    for i in range(n):
        (xa, ya), (xb, yb) = ring[i], ring[(i + 1) % n]
        if ya == yb:
            continue
        cross = ((ya > ys) != (yb > ys)) & (xs < (xb - xa) * (ys - ya) / (yb - ya) + xa)
        inside ^= cross
    return inside


def crowns(image, inside, mpp):
    """-> (crowns [(x, y, area_m2)], canopy share of the parcel 0-1). A crown pixel is darker than its ground by a margin that follows the
    picture's own contrast and is not grey (rock shadow, asphalt): its green leads its blue."""
    import numpy as np
    r, g, b = image[..., 0], image[..., 1], image[..., 2]
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    near = _box(lum, max(1, round(0.5 / mpp)))
    # the ground: the open, lighter part of the neighbourhood (crowns left out), so a crown in a dense patch is still darker than it. A crown is
    # darker than that ground by a fixed share (not by the parcel's own spread: that made every parcel ~40% canopy whatever grew on it).
    span = round(GROUND_M / mpp)
    first = near < _box(lum, span) * SEED_RATIO
    open_ = (~first).astype(np.float32)
    share_open = _box(open_, span)
    ground = np.where(share_open > 0.05, _box(lum * open_, span) / np.maximum(share_open, 1e-3), _box(lum, span) * 1.15)
    rel = 1.0 - near / np.maximum(ground, 1.0)
    leafy = _box(g - b, max(1, round(0.7 / mpp))) > LEAF_MARGIN
    canopy = (rel > DARK_SHARE) & ((ground - near) > MIN_STEP) & leafy
    solid = _box(rel, max(1, round(SOLID_M / mpp))) > DARK_SHARE * 0.8      # a crown is a blob; a crack's or a rock's thin shadow is not
    score = _box(np.where(canopy, rel, 0.0), max(1, round(0.9 / mpp)))
    gap = max(2, round(MIN_CROWN_M / mpp))
    h, w = score.shape
    p = np.pad(score, gap, mode='constant')
    peak = np.ones_like(score, dtype=bool)
    for dy in range(-gap, gap + 1):
        for dx in range(-gap, gap + 1):
            if dx * dx + dy * dy > gap * gap or (dx == 0 and dy == 0):
                continue
            other = p[gap + dy:gap + dy + h, gap + dx:gap + dx + w]
            peak &= (score > other) if (dy, dx) < (0, 0) else (score >= other)      # a flat top keeps one peak, not several
    peak &= canopy & solid & inside & (score > DARK_SHARE * 0.5)
    ys, xs = np.nonzero(peak)
    # a crown's size: the canopy pixels nearer to it than to any other peak, within 4 m
    reach = round(4.0 / mpp)
    out = []
    if len(xs):
        # Only peaks within reach can own a pixel. Strict comparison preserves
        # argmin's first-peak tie break without a pixels-by-peaks matrix.
        best = np.full((h, w), reach * reach + 1, dtype=np.int32)
        owner = np.full((h, w), -1, dtype=np.int32)
        for index, (x, y) in enumerate(zip(xs, ys)):
            left, right = max(0, x - reach), min(w, x + reach + 1)
            top, bottom = max(0, y - reach), min(h, y + reach + 1)
            window = np.s_[top:bottom, left:right]
            d2 = (np.arange(left, right) - x) ** 2 + (np.arange(top, bottom)[:, None] - y) ** 2
            closer = d2 < best[window]
            best[window][closer] = d2[closer]
            owner[window][closer] = index
        sizes = np.bincount(owner[canopy & inside & (owner >= 0)], minlength=len(xs))
        out = [(int(x), int(y), round(float(s) * mpp * mpp, 1)) for x, y, s in zip(xs, ys, sizes)]
    share = float((canopy & inside).sum()) / max(1, int(inside.sum()))
    return out, share


def _font(size):
    from PIL import ImageFont
    for path in ('/System/Library/Fonts/Supplemental/Arial.ttf', '/Library/Fonts/Arial.ttf', '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def draw(image, ring, found, *, title, mpp, max_side=1400):
    """The picture with the outline in red and a dot on each counted crown (yellow: grown, cyan: small). -> JPEG bytes."""
    from PIL import Image, ImageDraw
    pic = Image.fromarray(image.astype('uint8'))
    scale = min(1.0, max_side / max(pic.size))
    up = max(1.0, 900 / max(pic.size))              # a small parcel is shown larger, so its dots can be seen
    k = scale * up
    pic = pic.resize((round(pic.size[0] * k), round(pic.size[1] * k)), Image.LANCZOS)
    pen = ImageDraw.Draw(pic)
    pen.line([(x * k, y * k) for x, y in ring] + [(ring[0][0] * k, ring[0][1] * k)], fill=(255, 40, 40), width=3)
    dot = max(2.5, 1.2 / mpp * k)
    for x, y, area in found:
        colour = (255, 230, 0) if area >= LARGE_CROWN_M2 else (0, 230, 255)
        pen.ellipse([x * k - dot, y * k - dot, x * k + dot, y * k + dot], outline=(0, 0, 0), fill=colour)
    bar = 50.0 / mpp * k
    w, h = pic.size
    pen.rectangle([0, h - 30, w, h], fill=(0, 0, 0))
    font = _font(15)
    while len(title) > 10 and pen.textlength(title, font=font) > w - bar - 40:     # the title never runs into the scale bar
        title = title[:-2].rstrip() if '…' in title else title[:-3].rstrip() + '…'
    pen.text((8, h - 24), title, fill=(255, 255, 255), font=font)
    pen.line([(w - bar - 12, h - 10), (w - 12, h - 10)], fill=(255, 255, 255), width=3)
    pen.text((w - bar - 12, h - 28), '50 m', fill=(255, 255, 255), font=_font(13))
    out = io.BytesIO()
    pic.save(out, 'JPEG', quality=82, optimize=True)
    return out.getvalue()


def compare(sat, said, deed):
    """The satellite count beside the seller's and the deed's, in one short Turkish line. Grown crowns are set against the claim: young
    trees are not seen from the air, so a much lower count is a question to ask, not proof the seller is wrong."""
    claims = [(n, who) for n, who in ((said, 'İlanda'), (deed, 'Tapuda')) if n]
    if not claims:
        return 'İlanda ve tapuda ağaç sayısı yok; yalnız uydudan sayılan var.'
    bits = []
    for n, who in claims:
        ratio = sat / n
        verdict = ('uyumlu' if 0.7 <= ratio <= 1.4 else 'uydudan görünen çok daha az' if ratio < 0.4 else 'uydudan görünen daha az'
                   if ratio < 0.7 else 'uydudan görünen daha çok' if ratio <= 2.5 else 'uydudan görünen çok daha çok')
        bits.append(f'{who} {n} ağaç: {verdict} (oran {ratio:.1f})')
    return '; '.join(bits) + '.'


def notes(sat, said_quote, area_m2, sale_m2=None):
    """What the owner should know about this count, in a few short Turkish sentences (rules, no model)."""
    out = []
    dens = sat['large'] / (area_m2 / DONUM) if area_m2 else None
    if dens is not None:
        out.append(f'Dönümde ~{dens:.0f} iri taç' + (' (sık)' if dens >= 15 else ' (seyrek)' if dens < 5 else '') + '.')
    if sat['canopy'] >= 0.3:
        out.append('Örtü sık (%{:.0f}): bitişik taçlar birleşmiş ya da bir kümeye birkaç nokta düşmüş olabilir; zeytin ile maki ayrılamıyor.'.format(sat['canopy'] * 100))
    elif sat['canopy'] < 0.05:
        out.append('Parselde çok az ağaç örtüsü var: tarla, boş alan ya da genç fidan olabilir (genç zeytin bu çözünürlükte görünmez).')
    if sale_m2 and area_m2 and sale_m2 < 0.95 * area_m2:
        out.append(f'Satış hisseli ({sale_m2 / DONUM:.1f} / {area_m2 / DONUM:.1f} dönüm): uydu bütün parseli saydı, satılan paya düşen ~{sat["large"] * sale_m2 / area_m2:.0f} iri taç.')
    if said_quote and any(w in said_quote.lower() for w in ('yaşında', 'fidan', 'genç', 'yeni dikil')):
        out.append('İlanda genç/yeni dikilmiş ağaç söz ediliyor: uydu genç fidanları saymaz.')
    return ' '.join(out)


def count(ring, *, title='', get_tile=tile):
    """Count one parcel. -> (result dict, JPEG bytes)."""
    zoom = ZOOM
    try:
        image, local, mpp = picture(ring, get_tile=get_tile)
    except ValueError as error:
        if str(error) != 'parcel_too_large_for_picture':
            raise
        # Keep the tile ceiling. One coarser level still resolves the minimum crown diameter.
        zoom -= 1
        image, local, mpp = picture(ring, z=zoom, get_tile=get_tile)
    inside = _inside(image.shape[:2], local)
    found, share = crowns(image, inside, mpp)
    large = sum(1 for _, _, a in found if a >= LARGE_CROWN_M2)
    result = {'all': len(found), 'large': large, 'small': len(found) - large, 'canopy': round(share, 3), 'm_per_px': round(mpp, 3),
              'zoom': zoom, 'source': SOURCE, 'method': METHOD}
    jpeg = draw(image, local, found, title=f'{large} iri (sarı) + {len(found) - large} küçük (mavi) taç  ·  Esri World Imagery  ·  {title}', mpp=mpp)
    return result, jpeg


def imagery_date(lat, lon, *, fetch=_get):
    """The day the picture at this point was taken, from Esri's own metadata ("2025-05-23"), else None."""
    q = urllib.parse.urlencode({'geometry': f'{lon},{lat}', 'geometryType': 'esriGeometryPoint', 'sr': 4326, 'layers': 'all', 'tolerance': 0,
                                'mapExtent': f'{lon - 0.01},{lat - 0.01},{lon + 0.01},{lat + 0.01}', 'imageDisplay': '800,600,96',
                                'returnGeometry': 'false', 'f': 'json'})
    try:
        answer = json.loads(fetch('https://services.arcgisonline.com/arcgis/rest/services/World_Imagery/MapServer/identify?' + q))
    except (OSError, ValueError):
        return None
    for hit in answer.get('results') or []:
        day = str((hit.get('attributes') or {}).get('SRC_DATE') or '')
        if len(day) == 8 and day.isdigit():
            return f'{day[:4]}-{day[4:6]}-{day[6:]}'
    return None


DAILY_TREES = 40                   # parcels counted a round; new listings are few a day, the first run catches up over a few rounds


def run(region_key, store, *, db=None, limit=DAILY_TREES, ids=None, again=False, count_=count, when=imagery_date, now=time.time):
    """Count the crowns of found parcels with an outline and no count yet (or of `ids`), keep the result as `land['trees_sat']` and the dotted
    picture as a private evidence image. Esri saying stop (403/429) ends the step; nothing is tried around it. -> summary."""
    import urllib.error
    from verda.agency import olive, regions
    db = db or regions.region_db()
    rows = db.execute('SELECT listing_id, card, land FROM region_listings WHERE region=? AND gone=0 AND land IS NOT NULL ORDER BY first_seen',
                      (region_key,)).fetchall()
    order = {str(i): n for n, i in enumerate(ids)} if ids else None
    if order is not None:
        rows = sorted((r for r in rows if r['listing_id'] in order), key=lambda r: order[r['listing_id']])
    counted, skipped, stopped = 0, [], None
    for row in rows:
        land = json.loads(row['land'])
        if (land.get('trees_sat') or {}).get('method') == METHOD and not again:
            continue
        if not land.get('ring'):
            skipped.append((row['listing_id'], 'no_outline'))
            continue
        if limit is not None and counted >= limit:
            break
        card = json.loads(row['card'] or '{}')
        try:
            result, jpeg = count_(land['ring'], title=f"{card.get('title') or row['listing_id']}"[:60])
        except urllib.error.HTTPError as error:
            if error.code in (403, 429):
                stopped = f'esri_http_{error.code}'
                break
            skipped.append((row['listing_id'], f'http_{error.code}'))
            continue
        except (OSError, ValueError) as error:
            skipped.append((row['listing_id'], type(error).__name__ + ':' + str(error)[:60]))
            continue
        lat = sum(p[1] for p in land['ring']) / len(land['ring'])
        lon = sum(p[0] for p in land['ring']) / len(land['ring'])
        said = ((land.get('said') or {}).get('trees') or {})
        deed = olive.tree_count(land.get('property_type'))
        area = land.get('official_area_m2')
        with store.transaction() as con:
            saved = store.assets.save(con, listing_ref=f'{region_key}:{row["listing_id"]}', mode='local', observation_id=None,
                                      source_url=TILE_URL.split('/tile/')[0], position=900, data=jpeg, kind='trees', now=now())
        result.update({'asset': saved['id'], 'date': when(lat, lon), 'at': now(), 'said': said.get('count'), 'deed': deed,
                       'compare': compare(result['large'], said.get('count'), deed), 'note': notes(result, said.get('quote'), area, olive.sale_area(card, land)[0])})
        if result.get('zoom', ZOOM) < ZOOM:
            result['note'] = 'Geniş parsel, düşük çözünürlükte tahmin. ' + (result.get('note') or '')
        old = land.get('trees_sat') or {}
        if old.get('review') and old.get('date') == result['date']:      # a look at the same picture still holds after a recount
            result['review'] = old['review']
        land['trees_sat'] = result
        db.execute('UPDATE region_listings SET land=? WHERE region=? AND listing_id=?', (json.dumps(land, ensure_ascii=False), region_key, row['listing_id']))
        db.commit()
        counted += 1
    return {'counted': counted, 'skipped': skipped, 'stopped': stopped}


def set_review(region_key, listing_id, text, *, db=None, by='claude', now=time.time):
    """A person's (or Claude's) look at the dotted picture, kept beside the count: what the dots really are (olive rows, maki, pine, a
    field). Kept until the parcel is counted again."""
    from verda.agency import regions
    db = db or regions.region_db()
    row = db.execute('SELECT land FROM region_listings WHERE region=? AND listing_id=?', (region_key, listing_id)).fetchone()
    land = json.loads(row['land'])
    if not land.get('trees_sat'):
        raise ValueError('not_counted')
    land['trees_sat']['review'] = {'text': text, 'by': by, 'at': now()}
    db.execute('UPDATE region_listings SET land=? WHERE region=? AND listing_id=?', (json.dumps(land, ensure_ascii=False), region_key, listing_id))
    db.commit()
