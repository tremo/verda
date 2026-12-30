"""Official natural-sit check: the parcel's TKGM outline against the ministry's sit layer (SAYS, layer tabiatvarlik:VatandasSitAlani).

The same method the old system used (full-polygon overlay), done again here so the result is a v2 observation with its own provenance.
One request fetches a whole region's layer and the copy is kept. Read-only; the tool never decides anything: a rule turns the numbers into a
natural-sit value (facts.extract) and the rule engine does the rest.

The layer answers only a signed-in citizen, and a citizen signs in through e-Devlet. Verda reads it from a background tab of its own in the
owner's Chrome, with the sign-in found there. When that has run out (it lasts three hours) the tab presses the ministry's own two buttons,
"Vatandaş Girişi" and "e-Devlet ile Giriş"; with an open e-Devlet session that is all it takes. When e-Devlet wants the password, the owner's
login app (tkgm-giris) may be asked, and its own limits decide. No password, code or key passes through this file. The one consent form the
owner said yes to (CONSENT) is approved here; one that differs in anything is left to the owner. While the door stays closed the last copy
answers, with its date: sit areas change by ministry decision, rarely.
"""
import functools
import hashlib
import json
import os
import time
import urllib.parse
from pathlib import Path

from verda.agency.registry import ResourceBlocked, TransientToolError

HOME = 'https://says.csb.gov.tr'
LAYER_URL = 'https://tvksaysgis.csb.gov.tr/geoserver/tabiatvarlik/ows'
LAYER = 'tabiatvarlik:VatandasSitAlani'
BBOX = '27.20,36.55,28.00,37.00'                     # the Datça-Marmaris peninsulas
CACHE_SECONDS = 86400                                # a copy older than a day is renewed when the sign-in is open
RENEW_SECONDS = 7 * 86400                            # one older than a week is worth one of the login app's three logins a day
REST = 3600                                          # seconds a closed sign-in is left alone within one process
COUNTS_FROM = 0.05                                   # less than 5 % of the parcel inside a sit area is a boundary case, not a sit
DEGREES = {'1': 'first', '2': 'second', '3': 'third'}
# The zones of the 2012 natural-sit regulation that newer decisions use instead of degrees (e.g. Bafa, 3 Sep 2026). The owner has not studied
# what each allows yet: a parcel in one is shown in red and researched, never eliminated or cut on that alone.
ZONES = ('kesin korunacak hassas alan', 'nitelikli doğal koruma alanı', 'sürdürülebilir koruma ve kontrollü kullanım alanı')


class SignInNeeded(TransientToolError):
    """The sit map wants a sign-in that could not be done unattended. Not a stop of the source: the last copy answers meanwhile."""


# What the tab shows. Only this one word leaves the page, never the key.
STATE = """(() => {
  const seen = e => !!e && e.getClientRects().length > 0, one = s => document.querySelector(s);
  if (location.origin === 'https://says.csb.gov.tr') {
    let left = 0;
    try { left = JSON.parse(atob(localStorage.getItem('JWTKeycloakToken').split('.')[1].replace(/-/g, '+').replace(/_/g, '/'))).exp - Date.now() / 1000; } catch (e) {}
    return left > 120 ? 'open' : seen(one('button.btn-vatandas')) ? 'home' : 'wait';
  }
  if (location.origin === 'https://girisv2.csb.gov.tr') return seen(one('a#social-edevlet')) ? 'ministry' : 'wait';
  if (location.origin === 'https://giris.turkiye.gov.tr') return seen(one('#egpField')) ? 'password' : one('[name=fromAllowScopePage]') ? 'consent' : 'wait';
  return 'wait';
})()"""
PRESS = {'home': 'button.btn-vatandas', 'ministry': 'a#social-edevlet'}        # the ministry's own two buttons; nothing is ever typed
# What e-Devlet passes to the sit map: identity check, name, contact, address and basic information. The owner was shown this list and decided on
# 30 Dec 2026 that Verda approves it. The yes covers this form alone: another application, address or list is not approved.
CONSENT = {'client_id': '71b29141-d942-4e17-af9d-760c0a0431cb', 'redirect_uri': 'https://girisv2.csb.gov.tr/realms/csb/broker/edevlet/endpoint',
           'scope': 'openid Kimlik-Dogrula;Ad-Soyad;Iletisim-Bilgileri;Adres-Bilgileri;Temel-Bilgileri'}
APPROVE = """(want => {
  const base = 'https://giris.turkiye.gov.tr/OAuth2AuthorizationServer/AuthorizationController';
  const form = document.querySelector('#loginForm'), field = n => form?.querySelector('[name=' + n + ']')?.value;
  if (location.origin + location.pathname !== base || !form?.querySelector('[name=fromAllowScopePage]')) return 'wait';
  const button = form.querySelector('button[name=btn][type=submit]'), target = new URL(form.action);
  if (Object.entries(want).some(([name, value]) => field(name) !== value) || target.origin + target.pathname !== base + '/SaveScope' ||
      !button || button.innerText.trim() !== 'Onayla' || button.hasAttribute('formaction')) return 'changed';
  if (document.readyState !== 'complete' || button.disabled || !button.getClientRects().length) return 'wait';
  button.click();
  return 'approved';
})(""" + json.dumps(CONSENT) + ')'


class Page:
    """A background tab of Verda's own in the owner's Chrome, closed at the end. The owner's tabs are not touched."""
    cdp = target = session = None

    def __enter__(self):
        os.environ.setdefault('BU_NAME', 'verda')
        try:
            from browser_harness.admin import ensure_daemon
            from browser_harness.helpers import cdp
            from verda.agency.jev import register_tab
            ensure_daemon()
            self.cdp = cdp
            self.target = cdp('Target.createTarget', url=HOME + '/', background=True)['targetId']
            register_tab(self.target)                # closed later by the browser worker if this process dies first
            self.session = cdp('Target.attachToTarget', targetId=self.target, flatten=True)['sessionId']
        except Exception as error:
            self.__exit__()
            raise TransientToolError(f'says_browser_unavailable:{type(error).__name__}') from None
        return self

    def __exit__(self, *_):
        if self.target:
            try:
                self.cdp('Target.closeTarget', targetId=self.target, _response_timeout=5)
            except Exception:
                pass

    def js(self, expression, timeout=10):
        answer = self.cdp('Runtime.evaluate', session_id=self.session, expression=expression, awaitPromise=True, returnByValue=True, _response_timeout=timeout)
        return (answer.get('result') or {}).get('value')

    def state(self):
        try:
            return self.js(STATE) or 'wait'
        except Exception:                            # between two pages there is nothing to ask
            return 'wait'

    def press(self, selector):
        self.js(f'document.querySelector({json.dumps(selector)}).click()')

    def approve(self):
        """Presses "Onayla" on the form the owner said yes to. -> 'approved', 'changed' (nothing was pressed) or 'wait'."""
        try:
            return self.js(APPROVE) or 'wait'
        except Exception:                            # the page may leave before it answers; it is looked at again
            return 'wait'

    def fetch(self, url, timeout):
        """The page's own request, with the page's own key. -> (status, text)"""
        answer = json.loads(self.js(f"""(async () => {{
          const r = await fetch({json.dumps(url)}, {{headers: {{Authorization: 'Bearer ' + localStorage.getItem('JWTKeycloakToken'), Accept: 'application/json'}}}});
          return JSON.stringify([r.status, r.ok ? await r.text() : '']);
        }})()""", timeout) or '[0, ""]')
        return answer[0], answer[1]


def sign_in(tab, *, wait=45, sleep=time.sleep, clock=time.monotonic):
    """Brings the tab to an open sign-in without typing anything. Each button is pressed once, the owner's approved consent form too; a page that
    wants the password, or a consent the owner has not seen, is a SignInNeeded."""
    pressed, until = set(), clock() + wait
    while clock() < until:
        state = tab.state()
        if state == 'open':
            return
        if state == 'password':
            raise SignInNeeded('says_password_wanted')
        if state == 'consent' and state not in pressed:
            said = tab.approve()
            if said == 'changed':
                raise SignInNeeded('says_consent_changed')
            if said == 'approved':
                pressed.add(state)
        if state in PRESS and state not in pressed:
            pressed.add(state)
            tab.press(PRESS[state])
        sleep(0.7)
    raise SignInNeeded('says_sign_in_timeout')


def _read(url, timeout, page):
    try:
        with page() as tab:
            sign_in(tab)
            status, text = tab.fetch(url, timeout)
    except (SignInNeeded, TransientToolError):
        raise
    except Exception as error:                       # a browser that stopped answering is not an answer about the sit map
        raise TransientToolError(f'says_browser_failed:{type(error).__name__}') from None
    if status == 200:
        return text.encode()
    if status == 401:
        raise SignInNeeded('says_key_refused')
    if status in (403, 429):                         # the ministry says no or slow down: the source stops until the owner's yes
        raise ResourceBlocked(f'says_http_{status}')
    raise TransientToolError(f'says_server_{status}')


_closed = {'until': 0.0, 'why': ''}


def _get(url, timeout=60, *, login=False, page=Page, ask=None):
    """One read of the layer. `login`: may the owner's login app be asked, once, when e-Devlet wants the password?"""
    if not login and time.monotonic() < _closed['until']:
        raise SignInNeeded(_closed['why'])
    try:
        return _read(url, timeout, page)
    except SignInNeeded as closed:
        why = str(closed)
        if login and why != 'says_consent_changed':  # the login app would meet the same form: no login is spent on it
            from verda.agency.parcel_bridge import open_site
            said = (ask or open_site)('says')
            if said == 'READY':
                return _read(url, timeout, page)
            why += ':' + said
        _closed.update(until=time.monotonic() + REST, why=why)
        raise SignInNeeded(why) from None


def _save(path, text):
    """Whole or not at all: a half-written layer must never take the place of the last good copy."""
    path = Path(path)
    temp = path.with_name(path.name + '.new')
    temp.write_text(text)
    temp.replace(path)


def download(cache_path, fetch, bbox):
    """The layer's areas inside `bbox` (lon/lat), read now and kept as the new copy. An answer that is cut short, or that suddenly holds less than
    half of the last copy's areas, is refused: it would turn protected land into free land."""
    query = urllib.parse.urlencode({'service': 'WFS', 'version': '1.0.0', 'request': 'GetFeature', 'typeName': LAYER, 'outputFormat': 'application/json',
                                    'srsName': 'EPSG:4326', 'bbox': bbox + ',EPSG:4326'})
    raw = fetch(f'{LAYER_URL}?{query}')
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get('features'), list):
        raise ValueError('says_layer_unreadable')
    count, last = len(data['features']), saved_layer(cache_path)
    if isinstance(data.get('numberMatched'), int) and count < data['numberMatched']:
        raise TransientToolError('says_layer_cut_short')
    if last and count < len(last[0]['features']) / 2:
        raise TransientToolError(f"says_layer_shrank_{len(last[0]['features'])}_to_{count}")
    _save(cache_path, raw.decode() if isinstance(raw, bytes) else raw)
    return data


def current_layer(cache_path, now=None, fetch=None, bbox=BBOX, closed=None, renew=False):
    """-> (data, as_of, origin, why). The copy of the last day (unless `renew`); else the live layer; else the last copy ('saved_copy'), with why it
    could not be renewed. `closed`: the source is stopped for this reason and must not be asked. Without any copy the reason is raised."""
    now = time.time() if now is None else now
    saved = saved_layer(cache_path)
    if closed:
        if saved is None:
            raise ResourceBlocked(closed)
        return saved[0], saved[1], 'saved_copy', closed
    if saved and now - saved[1] < CACHE_SECONDS and not renew:
        return saved[0], saved[1], 'live', None
    try:
        data = download(cache_path, fetch or _get, bbox)
    except (TransientToolError, OSError, ValueError) as error:
        if saved is None:
            raise
        return saved[0], saved[1], 'saved_copy', str(error)[:120] or type(error).__name__
    return data, Path(cache_path).stat().st_mtime, 'live', None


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


def check(store, args, mode='local', now=None, fetch=None):
    """Agent tool `sit.says`. Every parcel of the sale is overlaid; the most restrictive answer stands for the sale. Without the outline of
    every parcel the answer says so and nothing is concluded."""
    listing = args['listing_id']
    now = time.time() if now is None else now
    parcels = sale_parcels(store, listing, mode) or [None]
    base = {'listing_id': listing, 'source': LAYER_URL, 'layer': LAYER, 'observed_at': now, **({'parcel_key': parcels[0]} if parcels[0] else {})}
    rings = {p: parcel_ring(store, listing, mode, p) for p in parcels}
    if any(r is None for r in rings.values()):
        return {**base, 'classification': 'no_geometry', 'missing': [p for p, r in rings.items() if r is None and p]}
    # While the source is stopped or its sign-in is closed the answer comes from the last copy and says so, with the copy's date, wherever it
    # is shown. The olive round renews this copy too (region_check). A new 403/429 still stops the source here, as a stop for the owner.
    data, as_of, origin, _ = current_layer(layer_path(store), now, fetch, closed=stopped_reason(store))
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


def region_layer_path(region_key, cache_dir=Path('.local')):
    from verda.agency import regions
    # the box is part of the name: a region that grew must not be checked against a copy of its old, smaller box
    box = hashlib.sha256(regions.region(region_key)['bbox'].encode()).hexdigest()[:8]
    return Path(cache_dir) / f'regions.says-{region_key}-{box}.json'


def _cut(data, bbox):
    """The areas that meet `bbox`: what the server answers for that box."""
    x0, y0, x1, y1 = map(float, bbox.split(','))
    kept = []
    for feature in data['features']:
        rings = [polygon[0] for polygon in _polygons(feature)]
        if rings:
            a0, b0, a1, b1 = _bounds(rings)
            if a0 <= x1 and a1 >= x0 and b0 <= y1 and b1 >= y0:
                kept.append(feature)
    return {'type': 'FeatureCollection', 'features': kept}


def region_layer(region_key, *, cache_dir=Path('.local'), now=None, fetch=None, closed=None, login=None, renew=False, also=None):
    """The region's layer the way `current_layer` answers, plus why the source has to stop, if it does. `login`: may the login app be asked (None:
    only when the copy is missing or older than a week)? `also`: Datça's copy, renewed from the same download when its box lies in the region's."""
    from verda.agency import regions
    bbox, now = regions.region(region_key)['bbox'], time.time() if now is None else now
    path = region_layer_path(region_key, cache_dir)
    saved, stopped = saved_layer(path), None
    if login is None:
        login = saved is None or now - saved[1] > RENEW_SECONDS
    try:
        data, as_of, origin, why = current_layer(path, now, fetch or functools.partial(_get, login=login), bbox, closed, renew)
    except ResourceBlocked as blocked:
        if saved is None:
            raise
        stopped = why = str(blocked)                 # the ministry refused: the copy answers, and the caller stops asking
        data, as_of, origin = saved[0], saved[1], 'saved_copy'
    if also and origin == 'live':
        x0, y0, x1, y1 = map(float, bbox.split(','))
        a0, b0, a1, b1 = map(float, BBOX.split(','))
        other = saved_layer(also)
        if x0 <= a0 and y0 <= b0 and x1 >= a1 and y1 >= b1 and (other is None or other[1] < as_of):
            _save(also, json.dumps(_cut(data, BBOX), ensure_ascii=False))
            os.utime(also, (as_of, as_of))
    return {'data': data, 'as_of': as_of, 'origin': origin, 'why': why, 'stopped': stopped if stopped != closed else None}


def region_check(region_key, *, db=None, cache_dir=Path('.local'), now=None, fetch=None, closed=None, login=None, also=None):
    """Every listing of the region with a known parcel, checked against the layer; the answer is kept in the listing's `land`. One layer request a
    day at most for the whole region. -> {'checked': n, 'in_area': [(listing_id, statuses)], 'layer_areas': n, 'as_of': time of the copy,
    'why': why the copy could not be renewed, 'stopped': the ministry's refusal, if there was one}"""
    from verda.agency import regions
    now = time.time() if now is None else now
    layer = region_layer(region_key, cache_dir=cache_dir, now=now, fetch=fetch, closed=closed, login=login, also=also)
    data = layer['data']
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
            said = {'method': 'parcel_outline', 'areas': [h for h in hits if h['share'] >= COUNTS_FROM],
                    'boundary': [h for h in hits if h['share'] < COUNTS_FROM], 'class': classify(found['fractions'])}
        else:
            said = {'method': 'parcel_centre', 'areas': status_at(centre[1], centre[0], data)}
        # only this answer is written, and only while the parcel is still the one it speaks about: other steps write into `land` at the same time
        db.execute("UPDATE region_listings SET land=json_set(land, '$.says', json(?)) WHERE region=? AND listing_id=? AND json_extract(land, '$.parcel_url') IS ?",
                   (json.dumps({'checked_at': now, 'layer_as_of': layer['as_of'], **said}, ensure_ascii=False), region_key, row['listing_id'], land.get('parcel_url')))
        checked += 1
        if said['areas']:
            in_area.append((row['listing_id'], [h['status'] for h in said['areas']]))
    db.commit()
    return {'checked': checked, 'in_area': in_area, 'layer_areas': len(data['features']), **{k: layer[k] for k in ('as_of', 'why', 'stopped')}}
