"""Official parcel lookup (TKGM), ported from the legacy `tkgm_parcel_batch.py`.

Read-only and quota-conscious: names must match exactly, the returned parcel must be the
one asked for, 403/429 stop the shared source. The network is injected so tests never call it.
"""
import json
import os
from pathlib import Path
import re
import time
import unicodedata
import urllib.error
import urllib.request

from verda.agency.registry import ResourceBlocked, TransientToolError
from verda.facts.model import ADA_GUESSES, area_matches

BASE = 'https://cbsapi.tkgm.gov.tr/megsiswebapi.v8.1/api'
RATE_CODES = {401, 403, 429}
MAX_RING = 200
_SUFFIX = re.compile(r'\s+(mh\.?|mah\.?|mahallesi)$', re.I)


def fold(value) -> str:
    text = str(value or '').strip().replace('ı', 'i').replace('İ', 'I')
    return ''.join(c for c in unicodedata.normalize('NFKD', text.casefold()) if not unicodedata.combining(c))


def clean_neighborhood(value) -> str:
    """"Yaka Mh." / "Köyler\\nYaka Mahallesi" -> "Yaka"."""
    last = str(value or '').strip().splitlines()[-1] if str(value or '').strip() else ''
    return _SUFFIX.sub('', last.strip()).strip()


def split_parcel(value) -> tuple[str, str]:
    match = re.fullmatch(r'\s*(0|[1-9][0-9]*)\s*/\s*([1-9][0-9]*)\s*', str(value or ''))
    if not match:
        raise ValueError('parcel must be ada/parsel: ada 0 or positive, parsel positive')
    return match[1], match[2]


def ada_no(props) -> str:
    """TKGM shows a parcel outside any block with an empty ada; the query and our keys call it 0 (Karaköy 0/1238, checked 14 Oct 2026)."""
    return str(props.get('adaNo') or '0')


def fetch_json(url, timeout=20.0):
    request = urllib.request.Request(url, headers={'Accept': 'application/json, application/geo+json',
                                                   'User-Agent': 'Verda-TKGM-Parcel-Verifier/2.0'})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode('utf-8'))


def _features(payload):
    if isinstance(payload, dict) and isinstance(payload.get('features'), list):
        return [f for f in payload['features'] if isinstance(f, dict)]
    return [f for f in payload if isinstance(f, dict)] if isinstance(payload, list) else []


def exact_admin_id(payload, requested) -> int:
    hits = []
    for feature in _features(payload):
        props = feature.get('properties') if isinstance(feature.get('properties'), dict) else feature
        if props.get('text') is not None and props.get('id') is not None and fold(props['text']) == fold(requested):
            hits.append(int(props['id']))
    if len(hits) != 1:
        names = sorted({str((f.get('properties') or f).get('text')) for f in _features(payload)
                        if fold(requested)[:4] in fold((f.get('properties') or f).get('text'))})[:8]
        raise ValueError(f'no single exact administrative match for {requested!r}; similar: {names}')
    return hits[0]


def parse_area(value) -> float:
    """TKGM prints areas in two styles depending on the endpoint: "1.053,41" and "1,053.41".
    With both separators the last one is the decimal point; a lone separator followed by exactly
    three digits is a thousands separator, otherwise it is the decimal point."""
    text = str(value).strip()
    if not re.fullmatch(r'\d{1,3}([.,]\d{3})*([.,]\d+)?|\d+([.,]\d+)?', text):
        raise ValueError('official area is not a number')
    seps = [c for c in text if c in '.,']
    if not seps:
        return float(text)
    last = text.rfind(seps[-1])
    decimal = len(set(seps)) == 2 or (len(seps) == 1 and len(text) - last - 1 != 3)
    whole, frac = (text[:last], text[last + 1:]) if decimal else (text, '')
    return float(whole.replace('.', '').replace(',', '') + ('.' + frac if frac else ''))


def validate_feature(payload, neighborhood, neighborhood_id, ada, parcel) -> dict:
    if not isinstance(payload, dict) or payload.get('type') != 'Feature':
        raise ValueError('response is not a GeoJSON Feature')
    props, geometry = payload.get('properties'), payload.get('geometry')
    if not isinstance(props, dict) or not isinstance(geometry, dict):
        raise ValueError('feature lacks properties or geometry')
    # The national platform's record has no neighbourhood name; its number, which is TKGM's own, must be the asked one either way.
    named = props.get('source') == 'ucbp' or fold(props.get('mahalleAd')) == fold(neighborhood)
    if not (named and str(props.get('mahalleId')) == str(neighborhood_id)
            and ada_no(props) == ada and str(props.get('parselNo')) == parcel):
        raise ValueError('returned parcel identity does not match the request')
    ring = (geometry.get('coordinates') or [[]])[0] if geometry.get('type') == 'Polygon' else None
    if not ring or len(ring) < 4 or ring[0] != ring[-1]:
        raise ValueError('geometry is not a closed Polygon')
    area = parse_area(props.get('alan'))
    if not area > 0:
        raise ValueError('official area is not positive')
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    return {'official_area_m2': area, 'property_type': props.get('nitelik'), 'raw_status': props.get('durum'),
            'geometry': {'type': 'Polygon', 'ring_points': len(ring), 'centroid': [round(sum(xs) / len(xs), 6), round(sum(ys) / len(ys), 6)],
                         'bbox': [min(xs), min(ys), max(xs), max(ys)],
                         **({'ring': [[round(x, 6), round(y, 6)] for x, y in ring]} if len(ring) <= MAX_RING else {'ring_omitted': True})}}


class BrowserTkgmFetcher:
    """Read-only TKGM v8.1 fetcher that uses the user's already-signed-in `parselsorgu.tkgm.gov.tr` Chrome tab via browser_harness.

    Never reads, prints, or stores credentials/cookies/tokens and never attempts e-Devlet sign-in: any `/login` redirect or
    401/403/429 stops immediately with `ResourceBlocked`.
    """

    _HOOK = """(() => {
      const origOpen = XMLHttpRequest.prototype.open;
      const origSend = XMLHttpRequest.prototype.send;
      window.__verda_tkgm = [];
      XMLHttpRequest.prototype.open = function(method, url) {
        this.__v_url = String(url || '');
        return origOpen.apply(this, arguments);
      };
      XMLHttpRequest.prototype.send = function() {
        if (this.__v_url && this.__v_url.toLowerCase().includes('/api/parsel/')) {
          this.addEventListener('loadend', () => {
            window.__verda_tkgm.push({url: this.__v_url, status: this.status, text: this.responseText || ''});
          });
        }
        return origSend.apply(this, arguments);
      };
    })();"""

    def __init__(self, timeout=12.0):
        self.timeout = timeout
        self._sid = None
        self._script_id = None
        self._cdp = None

    def _ensure_tab(self):
        if self._sid is not None:
            return
        os.environ.setdefault('BU_NAME', 'verda')
        try:
            from browser_harness.admin import ensure_daemon
            from browser_harness.helpers import cdp
            ensure_daemon()
            targets = cdp('Target.getTargets').get('targetInfos') or []
        except Exception as error:
            raise ResourceBlocked(f'tkgm_browser_unavailable:{type(error).__name__}') from None
        tabs = [t for t in targets if t.get('type') == 'page' and 'parselsorgu.tkgm.gov.tr' in (t.get('url') or '')
                and '/login' not in (t.get('url') or '')]
        if not tabs:
            raise ResourceBlocked('tkgm_login_required')
        self._cdp = cdp
        self._sid = cdp('Target.attachToTarget', targetId=tabs[0]['targetId'], flatten=True)['sessionId']
        cdp('Page.enable', session_id=self._sid)
        self._script_id = cdp('Page.addScriptToEvaluateOnNewDocument', session_id=self._sid, source=self._HOOK).get('identifier')

    def close(self):
        sid, script_id, cdp = self._sid, self._script_id, self._cdp
        self._sid = self._script_id = self._cdp = None
        if sid and cdp:
            try:
                if script_id:
                    cdp('Page.removeScriptToEvaluateOnNewDocument', session_id=sid, identifier=script_id, _response_timeout=5)
            except Exception:
                pass
            try:
                cdp('Target.detachFromTarget', sessionId=sid, _response_timeout=5)
            except Exception:
                pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _navigate_parcel(self, page_url, api_url):
        self._ensure_tab()
        cdp, sid = self._cdp, self._sid
        cdp('Page.navigate', session_id=sid, url=page_url)
        deadline = time.time() + self.timeout
        got = None
        while time.time() < deadline:
            time.sleep(0.18)
            raw = cdp('Runtime.evaluate', session_id=sid,
                      expression='JSON.stringify({href: location.href, items: window.__verda_tkgm || []})',
                      returnByValue=True)
            val = json.loads((raw.get('result') or {}).get('value') or '{}')
            href = val.get('href') or ''
            if '/login' in href or 'turkiye.gov.tr' in href:
                raise ResourceBlocked('tkgm_login_required')
            items = val.get('items') or []
            if items:
                got = items[-1]
                break
        if got is None:
            raise TransientToolError('tkgm_browser_timeout')
        status = int(got.get('status') or 0)
        if status == 200:
            return json.loads(got['text'])
        if status == 404:
            raise urllib.error.HTTPError(api_url, 404, 'Not Found', None, None)
        if status == 401:
            raise ResourceBlocked('tkgm_login_required')
        if status in (403, 429):
            raise ResourceBlocked(f'tkgm_http_{status}')
        if status >= 500 or status == 0:
            raise TransientToolError('tkgm_server_error')
        raise urllib.error.HTTPError(api_url, status, f'HTTP {status}', None, None)

    def __call__(self, url):
        m_idari = re.search(r'/api/parsel/(\d+)/(\d+)/(\d+)/?$', url, re.I)
        if m_idari:
            ident, ada, parsel = m_idari.groups()
            return self._navigate_parcel(f'https://parselsorgu.tkgm.gov.tr/ara/idari/{ident}/{ada}/{parsel}', url)
        m_coord = re.search(r'/api/parsel/([-0-9.]+)/([-0-9.]+)/?$', url, re.I)
        if m_coord:
            lat, lon = m_coord.groups()
            return self._navigate_parcel(f'https://parselsorgu.tkgm.gov.tr/ara/cografi/{lat}/{lon}', url)
        return fetch_json(url)


class TkgmClient:
    def __init__(self, cache_path=None, fetch=fetch_json, sleep=time.sleep, province='Muğla', district='Datça', delay=1.0):
        self.cache_path, self.fetch, self.sleep = Path(cache_path) if cache_path else None, fetch, sleep
        self.province, self.district, self.delay = province, district, delay

    def _get(self, url):
        try:
            return self.fetch(url)
        except urllib.error.HTTPError as error:
            if error.code in RATE_CODES:
                raise ResourceBlocked(f'tkgm_http_{error.code}') from None
            if error.code >= 500:
                raise TransientToolError('tkgm_server_error') from None
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            raise TransientToolError('tkgm_unreachable') from None

    def _neighborhood_id(self, name):
        cache = {}
        if self.cache_path and self.cache_path.exists():
            cache = json.loads(self.cache_path.read_text())
        known = {fold(k): v for k, v in cache.get('neighborhoods', {}).items()}
        if fold(name) in known:
            return int(known[fold(name)])
        if cache.get('complete'):
            similar = sorted(k for k in cache.get('neighborhoods', {}) if fold(name)[:4] in fold(k))[:8]
            raise ValueError(f'no single exact administrative match for {name!r}; similar: {similar}')
        province = exact_admin_id(self._get(BASE + '/idariYapi/ilListe'), self.province)
        self.sleep(self.delay)
        district = exact_admin_id(self._get(f'{BASE}/idariYapi/ilceListe/{province}'), self.district)
        self.sleep(self.delay)
        ident = exact_admin_id(self._get(f'{BASE}/idariYapi/mahalleListe/{district}'), name)
        self.sleep(self.delay)
        if self.cache_path:
            cache.setdefault('neighborhoods', {})[name] = ident
            tmp = self.cache_path.with_suffix('.tmp')
            tmp.write_text(json.dumps(cache, ensure_ascii=False))
            os.replace(tmp, self.cache_path)
        return ident

    def neighborhood_names(self):
        """TKGM's own neighbourhood names of the client's district (from cache when full, else three list requests). -> [name]."""
        if self.cache_path and self.cache_path.exists():
            cached = json.loads(self.cache_path.read_text())
            if cached.get('complete') and cached.get('neighborhoods'):
                return list(cached['neighborhoods'].keys())
        province = exact_admin_id(self._get(BASE + '/idariYapi/ilListe'), self.province)
        self.sleep(self.delay)
        district = exact_admin_id(self._get(f'{BASE}/idariYapi/ilceListe/{province}'), self.district)
        self.sleep(self.delay)
        payload = self._get(f'{BASE}/idariYapi/mahalleListe/{district}')
        self.sleep(self.delay)
        return [str((f.get('properties') or f).get('text')) for f in _features(payload) if (f.get('properties') or f).get('text')]

    def lookup_ada_unstated(self, args: dict, advertised_area) -> dict:
        """A listing that gives a parsel no and no ada ("Belirtilmemiş"): ada 0 is asked first and ada 1 only if 0 is not it. A guess is accepted only when
        the official area is the advertised one, because the same parsel number exists under other adas as other land (facts.model.ADA_GUESSES).
        The answer is the matching lookup, marked `ada_guess` (the fact layer checks the area again), or a not-found record that lists what was tried."""
        neighborhood = clean_neighborhood(args['neighborhood'])
        parsel_no = str(int(args['parsel_no']))
        tried = []
        for index, ada in enumerate(ADA_GUESSES):
            if index:
                self.sleep(self.delay)
            found = self.lookup({'neighborhood': neighborhood, 'parcel_key': f'{ada}/{parsel_no}'})
            tried.append({'parcel_key': found['parcel_key'], 'found': found['found'],
                          **({'official_area_m2': found['official_area_m2']} if found['found'] else {})})
            if found['found'] and area_matches(found['official_area_m2'], advertised_area):
                return {**found, 'ada_guess': {'parsel_no': parsel_no, 'advertised_area_m2': advertised_area, 'tried': tried}}
        return {'found': False, 'parcel_key': None, 'neighborhood': neighborhood, 'observed_at': time.time(),
                'ada_guess': {'parsel_no': parsel_no, 'advertised_area_m2': advertised_area, 'tried': tried}}

    def lookup(self, args: dict) -> dict:
        neighborhood = clean_neighborhood(args['neighborhood'])
        ada, parcel = split_parcel(args['parcel_key'])
        ident = self._neighborhood_id(neighborhood)
        url = f'{BASE}/parsel/{ident}/{ada}/{parcel}'
        base = {'parcel_key': f'{ada}/{parcel}', 'neighborhood': neighborhood, 'neighborhood_id': ident, 'source_url': url,
                **({'part': True} if args.get('part') else {}),         # one more parcel of a several-deed sale, not the listing's main parcel
                'parcel_url': f'https://parselsorgu.tkgm.gov.tr/#ara/idari/{ident}/{ada}/{parcel}', 'observed_at': time.time()}
        try:
            payload = self._get(url)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return {**base, 'found': False}
            raise RuntimeError(f'tkgm_http_{error.code}') from None
        return {**base, 'found': True, **validate_feature(payload, neighborhood, ident, ada, parcel)}
