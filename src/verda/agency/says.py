"""Official natural-sit check: the parcel's TKGM outline against the ministry's sit layer (SAYS, layer tabiatvarlik:VatandasSitAlani).

The same method the old system used (full-polygon overlay), done again here so the result is a v2 observation with its own provenance.
One request fetches the whole region's layer (58 areas); it is kept for a day. Read-only; the tool never decides anything: a rule turns
the numbers into a natural-sit value (facts.extract) and the rule engine does the rest.
"""
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from verda.agency.registry import ResourceBlocked

LAYER_URL = 'https://tvksaysgis.csb.gov.tr/geoserver/tabiatvarlik/ows'
LAYER = 'tabiatvarlik:VatandasSitAlani'
BBOX = '27.20,36.55,28.00,37.00'                     # the Datça-Marmaris peninsulas
CACHE_SECONDS = 86400
COUNTS_FROM = 0.05                                   # less than 5 % of the parcel inside a sit area is a boundary case, not a sit
DEGREES = {'1': 'first', '2': 'second', '3': 'third'}
# The zones of the 2012 natural-sit regulation that newer decisions use instead of degrees (e.g. Bafa, 3 Sep 2026). The owner has not studied
# what each allows yet: a parcel in one is shown in red and researched, never eliminated or cut on that alone.
ZONES = ('kesin korunacak hassas alan', 'nitelikli doğal koruma alanı', 'sürdürülebilir koruma ve kontrollü kullanım alanı')


BLOCKING_CODES = {401, 403, 429}          # the ministry's server asks for a login (401, since about 23 Oct 2026) or says slow down: the source stops, nothing is tried around it

# Since about 23 Oct 2026 the layer answers only a signed-in user. Verda signs in the way the ministry's own page does: its login service
# (Keycloak realm CSB) with the owner's own CSB account, username and password, never e-Devlet. The owner writes both into ENV_FILE
# (outside the repository); this code reads them and sends them only to the login form on LOGIN_HOST. Any screen other than the plain
# username/password form (a code, a captcha, a changed form) is a stop for the owner, never something to get around.
ENV_FILE = Path('.local/says.env')                   # SAYS_USERNAME=…  SAYS_PASSWORD=…   (the owner fills it in; chmod 600)
TOKEN_FILE = Path('.local/says-session.json')        # the signed-in session, kept until it runs out, so a login is not made per request
LOGIN_HOST = 'giris.csb.gov.tr'
AUTH_URL = f'https://{LOGIN_HOST}/auth/realms/CSB/protocol/openid-connect/auth'
CLIENT_ID = 'says-prod-af61807f-55c9-4518-8e83-d7c15b626b46'      # the ministry's own SAYS web client
REDIRECT = 'https://says.csb.gov.tr/'
EXCHANGE_URL = 'https://saysapi.csb.gov.tr/api/Account/KeycloakLogin'
BROWSER_UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36'
LOGIN_STOPS = ('captcha', 'otp', 'totp', 'doğrulama kodu', 'güvenlik kodu', 'one-time code', 'kc-otp')


class LoginStopped(ResourceBlocked):
    """The login could not be done unattended. The reason names what the owner has to do."""


def credentials(env_file=None):
    """(username, password) from the owner's file, or None when it is missing or incomplete."""
    path = Path(env_file or ENV_FILE)
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return None
    values = {}
    for line in lines:
        key, sep, value = line.partition('=')
        if sep and not line.lstrip().startswith('#'):
            values[key.strip()] = value.strip().strip('"').strip("'")
    user, password = values.get('SAYS_USERNAME'), values.get('SAYS_PASSWORD')
    return (user, password) if user and password else None


class _KeepRedirect(urllib.request.HTTPRedirectHandler):
    """Hands back the redirect to the SAYS page instead of following it: the session is in its fragment."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if newurl.startswith(REDIRECT):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener():
    import http.cookiejar
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()), _KeepRedirect())


def _form_action(page):
    import html
    import re
    match = re.search(r'<form[^>]*id="kc-form-login"[^>]*action="([^"]+)"', page) or re.search(r'<form[^>]*action="([^"]+)"', page)
    if not match:
        return None
    action = html.unescape(match.group(1))
    target = urllib.parse.urlparse(action)
    return action if target.scheme == 'https' and target.hostname == LOGIN_HOST else None


def _stopped_page(page):
    text = page.lower()
    return next((word for word in LOGIN_STOPS if word in text), None)


def login(env_file=None, now=None, opener=None):
    """Signs in with the owner's CSB account; -> {'access_token', 'expires_at'}. Raises LoginStopped with a reason the owner can act on."""
    import secrets
    now = time.time() if now is None else now
    pair = credentials(env_file)
    if pair is None:
        raise LoginStopped('says_login_not_configured')
    opener = opener or _opener()
    query = urllib.parse.urlencode({'client_id': CLIENT_ID, 'redirect_uri': REDIRECT, 'state': secrets.token_hex(16), 'response_mode': 'fragment',
                                    'response_type': 'id_token token', 'scope': 'openid', 'nonce': secrets.token_hex(16)})
    headers = {'User-Agent': BROWSER_UA, 'Accept-Language': 'tr-TR,tr;q=0.9'}
    with opener.open(urllib.request.Request(f'{AUTH_URL}?{query}', headers=headers), timeout=30) as response:
        page = response.read().decode('utf-8', 'replace')
    action = _form_action(page)
    if action is None or 'name="password"' not in page or _stopped_page(page):
        raise LoginStopped('says_login_form_changed')
    body = urllib.parse.urlencode({'username': pair[0], 'password': pair[1], 'credentialId': ''}).encode()
    request = urllib.request.Request(action, data=body, headers={**headers, 'Content-Type': 'application/x-www-form-urlencoded', 'Origin': 'null'})
    try:
        with opener.open(request, timeout=30) as response:
            page = response.read().decode('utf-8', 'replace')
            location = None
    except urllib.error.HTTPError as error:
        if error.code not in (301, 302, 303, 307, 308):
            if error.code == 429:
                raise LoginStopped('says_http_429') from None
            raise LoginStopped(f'says_login_http_{error.code}') from None
        location, page = error.headers.get('Location') or '', ''
    if not location:
        stop = _stopped_page(page)
        if stop:
            raise LoginStopped('says_login_needs_person')            # a code or a captcha: only the owner can pass it
        raise LoginStopped('says_login_rejected')                     # the form came back: wrong username or password, or a locked account
    fragment = urllib.parse.parse_qs(urllib.parse.urlparse(location).fragment)
    token = (fragment.get('access_token') or [None])[0]
    if not token:
        raise LoginStopped('says_login_rejected')
    # The ministry's page then trades the login for SAYS's own key (api/Account/KeycloakLogin); the layer and the API accept only that one.
    exchange = urllib.request.Request(EXCHANGE_URL, data=json.dumps({'token': token}).encode(),
                                      headers={**headers, 'Content-Type': 'application/json', 'Accept': 'application/json', 'Origin': 'https://says.csb.gov.tr', 'Referer': REDIRECT})
    try:
        with opener.open(exchange, timeout=30) as response:
            answer = json.loads(response.read() or b'{}')
    except urllib.error.HTTPError as error:
        raise LoginStopped(f'says_http_{error.code}' if error.code == 429 else f'says_exchange_http_{error.code}') from None
    except ValueError:
        raise LoginStopped('says_exchange_unreadable') from None
    key = answer.get('data') if isinstance(answer, dict) and not answer.get('hasError') else None
    if not isinstance(key, str) or not key:
        raise LoginStopped('says_exchange_refused')
    return {'access_token': key, 'expires_at': _expiry(key, now)}


def _expiry(jwt, now):
    """The key's own expiry less a margin; 10 minutes when it cannot be read."""
    import base64
    try:
        part = jwt.split('.')[1]
        claims = json.loads(base64.urlsafe_b64decode(part + '=' * (-len(part) % 4)))
        return float(claims['exp']) - 60
    except (IndexError, KeyError, TypeError, ValueError):
        return now + 600


def _save_session(session, token_file):
    import os
    path = Path(token_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as handle:
        json.dump(session, handle)


def session(env_file=None, token_file=None, now=None, fresh=False, sign_in=None):
    """The current sign-in: the saved one while it lasts, else a new login (saved for the next calls). None when no account is configured."""
    now = time.time() if now is None else now
    token_file = Path(token_file or TOKEN_FILE)
    if not fresh:
        try:
            saved = json.loads(token_file.read_text())
            if saved.get('access_token') and saved.get('expires_at', 0) > now:
                return saved
        except (OSError, ValueError):
            pass
    if credentials(env_file) is None:
        return None
    made = (sign_in or login)(env_file, now)
    _save_session(made, token_file)
    return made


def _plain_get(url, timeout=60, token=None):
    headers = {'User-Agent': 'verda/2 (read-only sit overlay)'}
    if token:
        headers.update({'Authorization': f'Bearer {token}', 'User-Agent': BROWSER_UA, 'Origin': 'https://says.csb.gov.tr', 'Referer': REDIRECT})
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as response:
        return response.read()


def browser_fetch(url, timeout=60):
    """Fetch a SAYS GeoServer URL from the user's already-signed-in `says.csb.gov.tr/citizen` Chrome tab via browser_harness.

    Never reads, prints, or stores tokens outside the browser and never automates e-Devlet sign-in.
    Returns response bytes on HTTP 200, None when no signed-in `/citizen` tab is open, or raises `ResourceBlocked` on 401/403/429.
    """
    import os
    os.environ.setdefault('BU_NAME', 'verda')
    try:
        from browser_harness.admin import ensure_daemon
        from browser_harness.helpers import cdp
        ensure_daemon()
        targets = cdp('Target.getTargets').get('targetInfos') or []
    except Exception:
        return None
    tabs = [t for t in targets if t.get('type') == 'page' and 'says.csb.gov.tr/citizen' in (t.get('url') or '')]
    if not tabs:
        return None
    sid = cdp('Target.attachToTarget', targetId=tabs[0]['targetId'], flatten=True)['sessionId']
    try:
        js = f"""(async () => {{
          const tok = localStorage.getItem('JWTKeycloakToken');
          if (!tok) return JSON.stringify({{status: 0, no_token: true}});
          const r = await fetch({json.dumps(url)}, {{
            headers: {{'Authorization': 'Bearer ' + tok, 'Accept': 'application/json'}}
          }});
          const text = r.ok ? await r.text() : '';
          return JSON.stringify({{status: r.status, text}});
        }})()"""
        res = cdp('Runtime.evaluate', session_id=sid, expression=js, awaitPromise=True, returnByValue=True, _response_timeout=timeout)
        val = json.loads((res.get('result') or {}).get('value') or '{}')
    finally:
        try:
            cdp('Target.detachFromTarget', sessionId=sid, _response_timeout=5)
        except Exception:
            pass
    if val.get('no_token'):
        return None
    status = int(val.get('status') or 0)
    if status == 200 and val.get('text'):
        return val['text'].encode('utf-8')
    if status in BLOCKING_CODES:
        raise ResourceBlocked(f'says_http_{status}')
    return None


def _get(url, timeout=60, *, env_file=None, token_file=None, get=_plain_get, current=session):
    """One read of the layer. Uses the user's open signed-in SAYS browser tab first when present; otherwise falls back to the CSB account."""
    if get is _plain_get and current is session:
        from_browser = browser_fetch(url, timeout=timeout)
        if from_browser is not None:
            return from_browser
    signed = current(env_file, token_file)
    for attempt in (0, 1):
        try:
            return get(url, timeout=timeout, token=signed and signed['access_token'])
        except urllib.error.HTTPError as error:
            if error.code == 401 and signed and attempt == 0:
                signed = current(env_file, token_file, fresh=True)
                continue
            if error.code == 401 and not signed:
                raise ResourceBlocked('says_login_not_configured') from None
            if error.code in BLOCKING_CODES:
                raise ResourceBlocked(f'says_http_{error.code}') from None      # one incident on the status page instead of a failed call per listing
            raise


def layer(cache_path, now=None, fetch=_get, bbox=BBOX):
    """The layer as parsed GeoJSON, from the day's cache or one request (the areas inside `bbox`, lon/lat)."""
    now = time.time() if now is None else now
    cache = Path(cache_path)
    if cache.is_file() and now - cache.stat().st_mtime < CACHE_SECONDS:
        return json.loads(cache.read_text())
    query = urllib.parse.urlencode({'service': 'WFS', 'version': '1.0.0', 'request': 'GetFeature', 'typeName': LAYER, 'outputFormat': 'application/json',
                                    'srsName': 'EPSG:4326', 'bbox': bbox + ',EPSG:4326'})
    raw = fetch(f'{LAYER_URL}?{query}')
    data = json.loads(raw)
    if not isinstance(data.get('features'), list):
        raise ValueError('says_layer_unreadable')
    cache.write_text(raw.decode() if isinstance(raw, bytes) else raw)
    return data


def layer_path(store):
    return store.path.parent / (store.path.name + '.says-layer.json')


def saved_layer(cache_path):
    """The last layer this system downloaded, whatever its age, with the time it was saved: (data, saved_at), or None when there is none.
    Sit areas change by ministry decision, rarely; a dated copy answers far better than no answer while the source is closed."""
    cache = Path(cache_path)
    try:
        data = json.loads(cache.read_text())
        if isinstance(data, dict) and isinstance(data.get('features'), list) and data['features']:
            return data, cache.stat().st_mtime
    except (OSError, ValueError):
        pass
    return None


def copy_day(store):
    """The day the saved copy of the layer was downloaded, as it is shown to the user ('23.10.2026'); None when there is no usable copy."""
    saved = saved_layer(layer_path(store))
    if saved is None:
        return None
    import datetime
    return datetime.date.fromtimestamp(saved[1]).strftime('%d.%m.%Y')


def stopped_reason(store):
    """Why the live source is stopped (the open incident's reason), or None while it is open."""
    with store.transaction() as con:
        row = con.execute("SELECT halted FROM resources WHERE key='says'").fetchone()
    return row['halted'] if row and row['halted'] else None


def _inside(x, y, rings):
    """Even-odd test over a polygon's rings (outer ring and holes)."""
    hit = False
    for ring in rings:
        j = len(ring) - 1
        for i in range(len(ring)):
            xi, yi, xj, yj = ring[i][0], ring[i][1], ring[j][0], ring[j][1]
            if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
                hit = not hit
            j = i
    return hit


def _polygons(feature):
    geometry = feature.get('geometry') or {}
    if geometry.get('type') == 'Polygon':
        return [geometry['coordinates']]
    if geometry.get('type') == 'MultiPolygon':
        return geometry['coordinates']
    return []


def _bounds(rings):
    xs = [p[0] for ring in rings for p in ring]
    ys = [p[1] for ring in rings for p in ring]
    return min(xs), min(ys), max(xs), max(ys)


def _degree(status):
    text = str(status or '')
    if text[:1].isdigit() and 'Doğal Sit' in text:
        return DEGREES.get(text[:1])
    return 'zone' if is_zone(text) else None


def is_zone(status):
    from verda.facts.text import fold
    text = fold(str(status or ''))
    return any(fold(zone) in text for zone in ZONES)


def overlap(ring, data, steps=48):
    """Share of the parcel (sampled on a grid) inside each sit degree, plus the areas touched.
    -> {'fractions': {'first': f, ...}, 'areas': [feature properties], 'inside': samples inside the parcel}"""
    x0, y0, x1, y1 = _bounds([ring])
    parcel = [ring]
    points = []
    for i in range(steps):
        for j in range(steps):
            x, y = x0 + (i + 0.5) * (x1 - x0) / steps, y0 + (j + 0.5) * (y1 - y0) / steps
            if _inside(x, y, parcel):
                points.append((x, y))
    covered = {'first': set(), 'second': set(), 'third': set(), 'zone': set()}
    touched = []
    for feature in data.get('features', []):
        degree = _degree((feature.get('properties') or {}).get('SitDurum'))
        hits = set()
        for polygon in _polygons(feature):
            bx0, by0, bx1, by1 = _bounds(polygon[:1])
            if bx1 < x0 or bx0 > x1 or by1 < y0 or by0 > y1:
                continue
            hits |= {n for n, (x, y) in enumerate(points) if bx0 <= x <= bx1 and by0 <= y <= by1 and _inside(x, y, polygon)}
        if hits:
            touched.append({**(feature.get('properties') or {}), 'share': round(len(hits) / max(1, len(points)), 3)})
            if degree:
                covered[degree] |= hits
    inside = max(1, len(points))
    return {'fractions': {k: round(len(v) / inside, 3) for k, v in covered.items()}, 'areas': touched, 'inside': len(points)}


def classify(fractions):
    """The most restrictive degree that covers at least COUNTS_FROM of the parcel, then a regulation zone; a sliver is only a boundary case."""
    for degree in ('first', 'second', 'third', 'zone'):
        if fractions.get(degree, 0) >= COUNTS_FROM:
            return degree
    return 'boundary' if any(fractions.values()) else 'none'


def parcel_ring(store, listing_id, mode, parcel=None):
    """The outline from the newest TKGM lookup that has one (of `parcel`, when named)."""
    with store.transaction() as con:
        rows = con.execute("SELECT payload FROM observations WHERE tool='tkgm.lookup' AND mode=? AND listing_ref=? ORDER BY captured_at DESC, id DESC", (mode, listing_id)).fetchall()
    for row in rows:
        try:
            payload = json.loads(row['payload'])
        except ValueError:
            continue
        if parcel and payload.get('parcel_key') != parcel:
            continue
        geometry = payload.get('geometry') or {}
        ring = geometry.get('ring')
        if geometry.get('type') == 'Polygon' and isinstance(ring, list) and len(ring) >= 4:
            return [[float(x), float(y)] for x, y in ring]
    return None


def sale_parcels(store, listing_id, mode):
    """The parcels of the sale as the facts stand (main first); empty when no parcel is known."""
    from verda.agency.research import fact_status
    facts = fact_status(store, listing_id, mode=mode).get('facts') or {}
    main = (facts.get('parcel_key') or {}).get('value') if isinstance(facts.get('parcel_key'), dict) else None
    listed = (facts.get('sale_parcels') or {}).get('value') if isinstance(facts.get('sale_parcels'), dict) else None
    return ([main] if main else []) + [p for p in (listed or []) if p != main]


ORDER = ('first', 'second', 'third', 'zone', 'boundary', 'none')


def check(store, args, mode='local', now=None, fetch=_get):
    """Agent tool `sit.says`. Every parcel of the sale is overlaid; the most restrictive answer stands for the sale. Without the outline of
    every parcel the answer says so and nothing is concluded."""
    listing = args['listing_id']
    now = time.time() if now is None else now
    parcels = sale_parcels(store, listing, mode) or [None]
    base = {'listing_id': listing, 'source': LAYER_URL, 'layer': LAYER, 'observed_at': now, **({'parcel_key': parcels[0]} if parcels[0] else {})}
    rings = {p: parcel_ring(store, listing, mode, p) for p in parcels}
    if any(r is None for r in rings.values()):
        return {**base, 'classification': 'no_geometry', 'missing': [p for p, r in rings.items() if r is None and p]}
    cache = layer_path(store)
    stopped = stopped_reason(store)
    if stopped:
        # The ministry's server is closed to us (it asks for a login since about 23 Oct 2026). Nothing is tried around that: the answer comes from
        # the copy saved on the last good day and says so, with the copy's date, wherever it is shown.
        saved = saved_layer(cache)
        if saved is None:
            raise ResourceBlocked(stopped)
        data, as_of, origin = saved[0], saved[1], 'saved_copy'
    else:
        data = layer(cache, now, fetch)
        as_of, origin = cache.stat().st_mtime if cache.is_file() else now, 'live'
    base.update(layer_as_of=as_of, layer_origin=origin)
    per = []
    for p, ring in rings.items():
        result = overlap(ring, data)
        per.append((p, classify(result['fractions']), result))
    parcel, classification, result = min(per, key=lambda x: ORDER.index(x[1]))
    strongest = {'first': '1.', 'second': '2.', 'third': '3.'}.get(classification)
    if strongest:
        areas = [a for a in result['areas'] if str(a.get('SitDurum', '')).startswith(strongest)]
    elif classification == 'zone':
        areas = [a for a in result['areas'] if is_zone(a.get('SitDurum'))]
    else:
        areas = result['areas']
    return {**base, 'classification': classification, 'fractions': result['fractions'], 'samples': result['inside'], 'feature_count': len(data['features']),
            'layer_sha256': hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16],
            **({'parcels': [{'parcel_key': p, 'classification': c, 'fractions': r['fractions']} for p, c, r in per]} if len(per) > 1 or per[0][0] else {}),
            'areas': [{'status': a.get('SitDurum'), 'decision_no': a.get('KararNo'), 'decision_date': a.get('KararTarih'), 'restrictions': a.get('Kisitlar'), 'share': a['share']}
                      for a in areas[:6]]}


def stale(store, listing_id, mode, parcels):
    """True when no sit overlay covers every parcel of the sale that has an official outline (none yet, or the parcels changed since)."""
    with store.transaction() as con:
        last = con.execute("SELECT payload, captured_at FROM observations WHERE tool='sit.says' AND mode=? AND listing_ref=? ORDER BY captured_at DESC, id DESC LIMIT 1",
                           (mode, listing_id)).fetchone()
        lookups = [(r['captured_at'], json.loads(r['payload'])) for r in con.execute(
            "SELECT payload, captured_at FROM observations WHERE tool='tkgm.lookup' AND mode=? AND listing_ref=? ORDER BY captured_at", (mode, listing_id))]
    outlined = {p.get('parcel_key') for _, p in lookups if (p.get('geometry') or {}).get('ring')}
    wanted = {p for p in parcels if p in outlined}
    if last is None:
        return bool(outlined)
    payload = json.loads(last['payload'])
    covered = {x['parcel_key'] for x in payload.get('parcels') or []} or {payload.get('parcel_key')}
    if covered == {None}:                                # an overlay from before parcels were named: the main parcel looked up last before it
        mains = [p.get('parcel_key') for at, p in lookups if at <= last['captured_at'] and p.get('found') and not p.get('part')]
        covered = {mains[-1]} if mains else set()
    return bool(wanted - covered)


# ---- regions outside Datça (agency/regions.py): the same layer over the region's box, answered per listing in the region's own store ----

def status_at(x, y, data):
    """The areas of the layer that contain the point, strictest first, as the layer names them (degree or the 2012 regulation's zone)."""
    hits = []
    for feature in data.get('features', []):
        if any(_inside(x, y, polygon) for polygon in _polygons(feature) if _in_box(x, y, polygon)):
            props = feature.get('properties') or {}
            hits.append({'status': props.get('SitDurum'), 'name': props.get('Adi') or props.get('Ad'), 'decision_no': props.get('KararNo'),
                         'decision_date': props.get('KararTarih')})
    return hits


def _in_box(x, y, polygon):
    x0, y0, x1, y1 = _bounds(polygon[:1])
    return x0 <= x <= x1 and y0 <= y <= y1


def region_check(region_key, *, db=None, cache_dir=Path('.local'), now=None, fetch=_get):
    """Every listing of the region with a known parcel centre, checked against the live layer; the answer is kept in the listing's `land`.
    One layer request per day for the whole region. -> {'checked': n, 'in_area': [(listing_id, statuses)], 'layer_areas': n}"""
    from verda.agency import regions
    spec = regions.region(region_key)
    now = time.time() if now is None else now
    # the box is part of the name: a region that grew must not be checked against a copy of its old, smaller box
    box = hashlib.sha256(spec['bbox'].encode()).hexdigest()[:8]
    data = layer(Path(cache_dir) / f'regions.says-{region_key}-{box}.json', now, fetch, bbox=spec['bbox'])
    db = db or regions.region_db()
    checked, in_area = 0, []
    for row in db.execute('SELECT listing_id, land FROM region_listings WHERE region=? AND land IS NOT NULL', (region_key,)).fetchall():
        land = json.loads(row['land'])
        centre = land.get('centre')
        if not centre:
            continue
        if land.get('ring'):
            # the whole parcel, as Datça does: an area counts from COUNTS_FROM of the parcel; a sliver is only a boundary case
            found = overlap(land['ring'], data)
            hits = [{'status': a.get('SitDurum'), 'name': a.get('Adi') or a.get('Ad'), 'decision_no': a.get('KararNo'),
                     'decision_date': a.get('KararTarih'), 'share': a['share']} for a in found['areas']]
            land['says'] = {'checked_at': now, 'method': 'parcel_outline', 'areas': [h for h in hits if h['share'] >= COUNTS_FROM],
                            'boundary': [h for h in hits if h['share'] < COUNTS_FROM], 'class': classify(found['fractions'])}
        else:
            hits = status_at(centre[1], centre[0], data)
            land['says'] = {'checked_at': now, 'method': 'parcel_centre', 'areas': hits}
        db.execute('UPDATE region_listings SET land=? WHERE region=? AND listing_id=?', (json.dumps(land, ensure_ascii=False), region_key, row['listing_id']))
        checked += 1
        if land['says']['areas']:
            in_area.append((row['listing_id'], [h['status'] for h in land['says']['areas']]))
    db.commit()
    return {'checked': checked, 'in_area': in_area, 'layer_areas': len(data['features'])}
