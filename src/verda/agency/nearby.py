"""Open-pit quarries and wind turbines near each olive parcel (owner, 14 Dec 2026: "1 numaranın yakınında maden var sanki").

Quarry dust settles on leaves and fruit, trucks share the dirt roads, and a licence can grow; a turbine a few hundred metres away is
noise and a service road. Both are shown on the card as warnings; they give or take no points (the owner decides).

Source: OpenStreetMap through the public Overpass API, one request per region for the whole box, kept for a week. OSM is volunteer
data: a mapped quarry is real, a missing one proves nothing (the Yeşilköy pit east of 111/256 is only partly drawn). A 403/429 stops
the step for the channel like any other source.
"""
import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

OVERPASS = 'https://overpass-api.de/api/interpreter'
SOURCE = 'OpenStreetMap (Overpass)'
CACHE_SECONDS = 7 * 86400
QUARRY_WARN_KM, QUARRY_BAD_KM, WIND_WARN_KM = 2.0, 1.0, 1.0
BLOCKING = {403, 429}


def query(bbox):
    """bbox 'lon0,lat0,lon1,lat1' -> Overpass QL for quarries/mines (with outlines) and wind turbines."""
    lon0, lat0, lon1, lat1 = bbox.split(',')
    box = f'({lat0},{lon0},{lat1},{lon1})'
    return (f'[out:json][timeout:120];(nwr["landuse"="quarry"]{box};nwr["industrial"="mine"]{box};node["man_made"="mineshaft"]{box};'
            f'nwr["power"="generator"]["generator:source"="wind"]{box};);out geom tags;')


def _fetch(bbox):
    body = urllib.parse.urlencode({'data': query(bbox)}).encode()
    req = urllib.request.Request(OVERPASS, data=body, headers={'User-Agent': 'verda-olive-research'})
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.loads(r.read())


def layer(cache_path, bbox, now=time.time, fetch=_fetch):
    """-> {'at', 'quarries': [[[lon, lat], ...], ...], 'winds': [[lon, lat], ...]} from the week's cache or one request."""
    path = Path(cache_path)
    if path.exists():
        kept = json.loads(path.read_text())
        if kept.get('bbox') == bbox and now() - kept.get('at', 0) < CACHE_SECONDS:
            return kept
    raw = fetch(bbox)
    quarries, winds = [], []
    for e in raw.get('elements', []):
        tags = e.get('tags') or {}
        if tags.get('power') == 'generator':
            point = [e['lon'], e['lat']] if 'lon' in e else _centre(e)
            if point:
                winds.append(point)
            continue
        pts = [[p['lon'], p['lat']] for p in e.get('geometry') or [] if p]
        if not pts and 'members' in e:
            pts = [[p['lon'], p['lat']] for m in e['members'] for p in m.get('geometry') or [] if p]
        if not pts and 'lon' in e:
            pts = [[e['lon'], e['lat']]]
        if pts:
            quarries.append(pts)
    kept = {'at': now(), 'bbox': bbox, 'source': SOURCE, 'quarries': quarries, 'winds': winds}
    path.write_text(json.dumps(kept))
    return kept


def _centre(e):
    b = e.get('bounds')
    return [(b['minlon'] + b['maxlon']) / 2, (b['minlat'] + b['maxlat']) / 2] if b else None


def _km(a, b):
    lat = math.radians((a[1] + b[1]) / 2)
    return math.hypot((a[0] - b[0]) * 111.32 * math.cos(lat), (a[1] - b[1]) * 110.57)


def _inside(point, ring):
    x, y, hit = point[0], point[1], False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / ((y2 - y1) or 1e-12) + x1:
            hit = not hit
    return hit


def _dense(ring, step_km=0.05):
    """The outline with extra points every ~50 m, so a long straight edge is measured along its length, not only at its corners."""
    out = []
    for a, b in zip(ring, ring[1:] + ring[:1]):
        n = max(1, int(_km(a, b) / step_km))
        out += [[a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n] for k in range(n)]
    return out or ring


REACH_KM = 20.0                                      # farther than this is "none near" (None)


def distances(ring, data):
    """-> the parcel's nearest quarry and turbine within REACH_KM (km, 0 when they overlap) and how many are within the warning distances."""
    edge = _dense([list(p) for p in ring])
    middle = [sum(p[0] for p in edge) / len(edge), sum(p[1] for p in edge) / len(edge)]
    span = max(_km(middle, p) for p in edge)
    q = []
    for pts in data['quarries']:
        if min(_km(middle, p) for p in pts[::max(1, len(pts) // 8)]) > REACH_KM + span + 5:
            continue                                     # far away: not measured
        if len(pts) > 2 and (any(_inside(p, pts) for p in edge[::5]) or any(_inside(p, edge) for p in pts[::3])):
            q.append(0.0)
            continue
        coarse = min(_km(a, b) for a in edge[::4] for b in pts)
        if coarse < 3:                                   # close: measured along the quarry's edges too
            coarse = min(_km(a, b) for a in edge for b in (_dense(pts) if len(pts) > 1 else pts))
        if coarse <= REACH_KM:
            q.append(coarse)
    w = [d for d in (min(_km(a, t) for a in edge[::4]) for t in data['winds'] if _km(middle, t) < REACH_KM + span) if d <= REACH_KM]
    return {'quarry_km': round(min(q), 2) if q else None, 'quarries_2km': sum(1 for d in q if d < QUARRY_WARN_KM),
            'wind_km': round(min(w), 2) if w else None, 'winds_1km': sum(1 for d in w if d < WIND_WARN_KM)}


def run(region_key, store, *, db=None, fetch=_fetch, now=time.time, again=False):
    """Measures the parcels not measured yet (new listings; owner, 14 Dec 2026: "yeni ilan geldikçe bakılsın"), or all with `again`.
    The map is asked only when there is something to measure. -> {'checked', 'near_quarry', 'stopped'}."""
    from verda.agency import regions
    spec = regions.REGIONS[region_key]
    db = db or regions.region_db(store.path)
    todo = []
    for listing_id, raw in db.execute('SELECT listing_id, land FROM region_listings WHERE region=? AND gone=0 AND land IS NOT NULL', (region_key,)).fetchall():
        land = json.loads(raw)
        ring = land.get('ring') or ([[land['centre'][1], land['centre'][0]]] if land.get('centre') else None)
        if ring and (again or not land.get('nearby')):
            todo.append((listing_id, land, ring))
    if not todo:
        return {'checked': 0, 'near_quarry': [], 'stopped': None}
    try:
        data = layer(Path(store.path).parent / f'regions.nearby-{region_key}.json', spec['bbox'], now, fetch)
    except urllib.error.HTTPError as error:
        if error.code in BLOCKING:                   # a refusal: the channel stops until the owner's yes
            return {'checked': 0, 'near_quarry': [], 'stopped': f'overpass_http_{error.code}'}
        return {'checked': 0, 'near_quarry': [], 'stopped': None, 'error': f'overpass_http_{error.code}'}   # busy server: next round
    near = []
    for listing_id, land, ring in todo:
        found = distances(ring, data)
        found.update({'source': SOURCE, 'layer_at': data['at'], 'at': now(), 'method': 'outline' if land.get('ring') else 'centre'})
        land['nearby'] = found
        db.execute('UPDATE region_listings SET land=? WHERE region=? AND listing_id=?', (json.dumps(land, ensure_ascii=False), region_key, listing_id))
        if found['quarry_km'] is not None and found['quarry_km'] < QUARRY_WARN_KM:
            near.append(listing_id)
    db.commit()
    return {'checked': len(todo), 'near_quarry': near, 'stopped': None}


def flags(land):
    """-> the card's warnings for this parcel (no points)."""
    n = land.get('nearby') or {}
    out = []
    q, w = n.get('quarry_km'), n.get('wind_km')
    if q is not None and q < QUARRY_WARN_KM:
        where = 'parselde ya da bitişiğinde' if q == 0 else f'{round(q * 1000, -1):.0f} m'
        out.append({'tone': 'bad' if q < QUARRY_BAD_KM else 'warn',
                    'text': f'açık ocak/maden {where}' + (f" (2 km içinde {n['quarries_2km']})" if n.get('quarries_2km', 0) > 1 else '') + ': toz, kamyon yolu, ruhsat genişleme riski'})
    if w is not None and w < WIND_WARN_KM:
        out.append({'tone': 'warn', 'text': f'rüzgâr türbini {round(w * 1000, -1):.0f} m'})
    return out
