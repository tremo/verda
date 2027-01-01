"""Read-only Hepsiemlak scanner for the olive-grove channel (agency/regions.py).

Hepsiemlak blocks direct HTTP clients (403), so this scanner uses one background tab of Verda's own in the owner's Chrome via
`browser_harness` (the same pattern as `agency/says.py`) and performs gentle, paced same-origin `fetch()` calls. Listings are stored in
`region_listings` under `he:<id>`, so they never collide with Sahibinden or Emlakjet and flow through the same parcel, terrain, sit,
text-reading, tree-count, nearby, road, ranking, and dashboard pipeline.

Read-only. Any 401/403/429 or challenge/CAPTCHA stops the scan immediately; nothing is tried around it.
"""
import html as html_mod
import json
import os
import re
import time
from urllib.parse import urlparse

from verda.agency import regions
from verda.agency.registry import ResourceBlocked, TransientToolError

BASE = 'https://www.hepsiemlak.com'
PREFIX = 'he:'
MAX_PAGES = 15
MAX_EXTRA_PAGES = 5
CORE_LAND_TOWNS = ('cine', 'soke', 'milas', 'karpuzlu', 'kocarli', 'karacasu')
EXTRA_CATEGORIES = ('tarla', 'arsa')
DEFAULT_DELAY = 1.5
BLOCKING_CODES = {401, 403, 429}
# Towns whose bare slug collides on hepsiemlak.com (another province's town or a property type word like "köşk").
PROVINCE_PREFIX_TOWNS = {'yenipazar', 'kosk'}
CAPTCHA_MARKERS = (
    'cf-browser-verification',
    'just a moment',
    'challenges.cloudflare.com',
    'turnstile',
    'g-recaptcha',
    'hcaptcha',
)
_JSONLD = re.compile(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.S | re.I)
_SPEC_ROW = re.compile(
    r'<th[^>]*>.*?<span[^>]*class=["\'][^"\']*txt-ellipsis[^"\']*["\'][^>]*>(.*?)</span>.*?</th>\s*'
    r'<td[^>]*>.*?<span[^>]*class=["\'][^"\']*value-txt[^"\']*["\'][^>]*>(.*?)</span>',
    re.S | re.I,
)
_DESC_DIV = re.compile(r'<div[^>]*class=["\'][^"\']*description-content[^"\']*["\'][^>]*>(.*?)</div>', re.S | re.I)
_TAGS = re.compile(r'<[^>]+>')
_ATTR_MAP = {
    'tapu durumu': 'tapu durumu',
    'imar durumu': 'imar durumu',
    'metrekare': 'm²',
    'ilan no': 'ilan no',
    'son güncelleme': 'ilan tarihi',
    'arsa tipi': 'emlak tipi',
    'krediye uygunluk': 'krediye uygunluk',
    'takas': 'takas',
    'kat karşılığı': 'kat karşılığı',
    'kimden': 'kimden',
}


def town_url(region_key, town, page=1, *, category='zeytinlik'):
    """Result page on hepsiemlak.com for one configured town of the region."""
    spec = regions.region(region_key)
    if town not in spec['towns']:
        raise ValueError('Unknown town')
    if town in PROVINCE_PREFIX_TOWNS:
        slug = spec['towns'][town].rstrip('/').rsplit('/', 1)[-1]
    else:
        slug = town
    url = f'{BASE}/{slug}-satilik/{category}'
    return f'{url}?page={page}' if page > 1 else url


def _check_challenge(text):
    lower = (text or '').lower()
    if any(marker in lower for marker in CAPTCHA_MARKERS):
        raise ResourceBlocked('hepsiemlak_captcha')


class BrowserSession:
    """One background tab in the owner's Chrome (same pattern as `says.Page`), closed at the end."""

    cdp = target = session = None

    def __init__(self, *, home=BASE + '/cine-satilik/zeytinlik'):
        self.home = home

    def __enter__(self):
        os.environ.setdefault('BU_NAME', 'verda')
        try:
            from browser_harness.admin import ensure_daemon
            from browser_harness.helpers import cdp
            from verda.agency.jev import register_tab
            ensure_daemon()
            self.cdp = cdp
            self.target = cdp('Target.createTarget', url=self.home, background=True)['targetId']
            register_tab(self.target)
            self.session = cdp('Target.attachToTarget', targetId=self.target, flatten=True)['sessionId']
            for _ in range(40):
                if self._js('document.readyState', timeout=10) == 'complete':
                    break
                time.sleep(0.25)
            time.sleep(1.0)
        except Exception as error:
            self.__exit__()
            raise TransientToolError(f'hepsiemlak_browser_unavailable:{type(error).__name__}') from None
        return self

    def __exit__(self, *_):
        if self.target:
            try:
                self.cdp('Target.closeTarget', targetId=self.target, _response_timeout=5)
            except Exception:
                pass
            self.target = self.session = None

    def _js(self, expression, timeout=25):
        answer = self.cdp(
            'Runtime.evaluate',
            session_id=self.session,
            expression=expression,
            awaitPromise=True,
            returnByValue=True,
            _response_timeout=timeout,
        )
        return (answer.get('result') or {}).get('value')

    def fetch(self, url, timeout=25.0):
        """Same-origin fetch inside the Chrome tab. 401/403/429 or CAPTCHA raises ResourceBlocked; 404 returns None."""
        parsed = urlparse(url)
        path = parsed.path + (f'?{parsed.query}' if parsed.query else '')
        raw = self._js(
            f"""(async () => {{
              try {{
                const r = await fetch({json.dumps(path)}, {{credentials: 'same-origin'}});
                const text = r.status === 200 ? await r.text() : '';
                return JSON.stringify({{status: r.status, url: r.url, text}});
              }} catch (e) {{
                return JSON.stringify({{status: 0, error: String(e)}});
              }}
            }})()""",
            timeout=timeout,
        )
        try:
            payload = json.loads(raw or '{}')
        except ValueError:
            raise TransientToolError('hepsiemlak_invalid_response') from None
        status = payload.get('status') or 0
        if status in BLOCKING_CODES:
            raise ResourceBlocked(f'hepsiemlak_http_{status}')
        if status == 404:
            return None
        if status != 200:
            raise TransientToolError(f'hepsiemlak_http_{status}')
        text = payload.get('text') or ''
        _check_challenge(text)
        final_path = urlparse(payload.get('url') or '').path.rstrip('/')
        if '-satilik/' in parsed.path and '-satilik/' not in final_path:
            return ''
        return text


def _jsonld_nodes(html):
    nodes = []
    for raw in _JSONLD.findall(html or ''):
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if isinstance(data, dict) and isinstance(data.get('@graph'), list):
            nodes.extend(n for n in data['@graph'] if isinstance(n, dict))
        elif isinstance(data, list):
            nodes.extend(n for n in data if isinstance(n, dict))
        elif isinstance(data, dict):
            nodes.append(data)
    return nodes


def _parse_number(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    match = re.search(r'\d[\d.,]*', str(value))
    if not match:
        return None
    token = match.group(0)
    if re.fullmatch(r'\d{1,3}(?:\.\d{3})+(?:,\d+)?', token):
        token = token.replace('.', '').replace(',', '.')
    elif ',' in token and '.' not in token:
        token = token.replace(',', '.')
    elif '.' in token and ',' in token:
        token = token.replace('.', '').replace(',', '.')
    try:
        return float(token)
    except ValueError:
        return None


def _listing_id(url):
    match = re.search(r'/(\d+-\d+)(?:[/?#]|$)', str(url or ''))
    return PREFIX + match.group(1) if match else None


def _images(raw):
    if isinstance(raw, str) and raw.startswith('http'):
        return [raw]
    if isinstance(raw, list):
        return [u for u in raw if isinstance(u, str) and u.startswith('http')]
    return []


def _clean_text(fragment):
    text = re.sub(r'</?(?:p|br|div|li|tr)\b[^>]*>', '\n', str(fragment or ''), flags=re.I)
    text = html_mod.unescape(_TAGS.sub('', text))
    lines = [' '.join(line.split()) for line in text.splitlines()]
    return '\n'.join(line for line in lines if line).strip()


def _area_from_about(about):
    for prop in (about or {}).get('additionalProperty') or []:
        if not isinstance(prop, dict):
            continue
        name = str(prop.get('name') or '').replace('İ', 'i').replace('I', 'ı').lower().strip()
        if any(word in name for word in ('alan', 'metrekare', 'm2', 'm²')):
            val = _parse_number(prop.get('value'))
            if val:
                return val
    return None


def _is_olive_title(title):
    return 'zeytin' in str(title or '').replace('İ', 'i').replace('I', 'ı').lower()


def parse_search(html, *, page=1, min_area_m2=0, max_price_tl=None, require_olive=False):
    """Parse one Hepsiemlak search page -> {'cards': [...], 'total_cards': int, 'has_more': bool}."""
    if not html:
        return {'cards': [], 'total_cards': 0, 'has_more': False}
    _check_challenge(html)
    cards, seen, total = [], set(), 0
    for node in _jsonld_nodes(html):
        if node.get('@type') != 'ItemList':
            continue
        for entry in node.get('itemListElement') or []:
            item = entry.get('item') if isinstance(entry, dict) else None
            if not isinstance(item, dict) or item.get('@type') != 'RealEstateListing':
                continue
            url = str(item.get('url') or '').strip()
            if not url.startswith(BASE + '/'):
                continue
            lid = _listing_id(url)
            if not lid or lid in seen:
                continue
            seen.add(lid)
            total += 1
            title = str(item.get('name') or '').strip()
            if require_olive and not _is_olive_title(title):
                continue
            about = item.get('about') if isinstance(item.get('about'), dict) else {}
            area = _area_from_about(about)
            offers = item.get('offers') if isinstance(item.get('offers'), dict) else {}
            price = _parse_number(offers.get('price'))
            if area is None or area < min_area_m2:
                continue
            if price is None or price <= 0 or (max_price_tl is not None and price > max_price_tl):
                continue
            street = str((about.get('address') or {}).get('streetAddress') or '').strip()
            neighborhood = street.split(',', 1)[0].strip() if street else ''
            cards.append({
                'listing_id': lid,
                'source': 'hepsiemlak',
                'title': title,
                'url': url,
                'price_tl': price,
                'area_m2': area,
                'neighborhood': neighborhood,
                'photos': _images(about.get('image')),
            })
    has_more = total > 0 and bool(re.search(rf'[?&]page={page + 1}\b', html))
    return {'cards': cards, 'total_cards': total, 'has_more': has_more}


def parse_detail(html, card):
    """Parse one Hepsiemlak detail page into Verda's detail dict, {'unavailable': True}, or None."""
    if html is None:
        return {'unavailable': True}
    _check_challenge(html)
    nodes = _jsonld_nodes(html)
    listing = next((n for n in nodes if n.get('@type') == 'RealEstateListing'), None)
    specs = []
    for raw_k, raw_v in _SPEC_ROW.findall(html):
        k = _clean_text(raw_k)
        v = _clean_text(raw_v)
        if k and v:
            specs.append((k, v))
    if listing is None and not specs:
        lower = html.lower()
        if any(phrase in lower for phrase in ('aradığınız sayfaya ulaşılamıyor', 'ilan yayında değil', 'yayından kaldırıldı')):
            return {'unavailable': True}
        return None
    attributes = {}
    for raw_k, val in specs:
        key_low = raw_k.replace('İ', 'i').replace('I', 'ı').lower().strip()
        if 'ada' in key_low and 'parsel' in key_low:
            parts = [p.strip() for p in val.split('/')]
            if len(parts) >= 2:
                if parts[0] and parts[0] not in ('-', '0'):
                    attributes['ada no'] = parts[0]
                if parts[1] and parts[1] not in ('-', '0'):
                    attributes['parsel no'] = parts[1]
            elif parts and parts[0] and parts[0] not in ('-', '0'):
                attributes['parsel no'] = parts[0]
            continue
        if key_low == 'ada no' or key_low == 'ada':
            attributes['ada no'] = val
            continue
        if key_low == 'parsel no' or key_low == 'parsel':
            attributes['parsel no'] = val
            continue
        attributes[_ATTR_MAP.get(key_low, key_low)] = val

    about = (listing or {}).get('about') if isinstance((listing or {}).get('about'), dict) else {}
    offers = (listing or {}).get('offers') if isinstance((listing or {}).get('offers'), dict) else {}
    street = str((about.get('address') or {}).get('streetAddress') or '').strip()
    neighborhood = street.split(',', 1)[0].strip() if street else str(card.get('neighborhood') or '').strip()
    area = _parse_number(attributes.get('m²')) or _area_from_about(about) or card.get('area_m2')
    price = _parse_number(offers.get('price')) or card.get('price_tl')
    photos = _images(about.get('image')) or list(card.get('photos') or [])
    desc_match = _DESC_DIV.search(html)
    description = _clean_text(desc_match.group(1)) if desc_match else ''
    return {
        'listing_id': card['listing_id'],
        'source': 'hepsiemlak',
        'url': card.get('url') or (listing or {}).get('url'),
        'title': str((listing or {}).get('name') or card.get('title') or '').strip(),
        'price_tl': price,
        'area_m2': area,
        'neighborhood': neighborhood,
        'description': description,
        'attributes': attributes,
        'photos': photos,
    }


def _scan_with(region_key, db, fetch, sleep, delay, towns, read_details, max_details, include_land, now):
    spec = regions.region(region_key)
    summary = {
        'region': region_key,
        'source': 'hepsiemlak',
        'towns': {},
        'cards_matched': 0,
        'details_read': 0,
        'details_wanted': 0,
        'gone': 0,
        'stopped': None,
    }
    wanted, cards_by_id = [], {}
    requested = False

    def pause():
        nonlocal requested
        if requested and delay > 0:
            sleep(delay)
        requested = True

    for town in towns or list(spec['towns']):
        pages = matched = 0
        seen, complete = set(), True
        cats = [('zeytinlik', MAX_PAGES, False)]
        if include_land and town in CORE_LAND_TOWNS:
            cats.extend((cat, MAX_EXTRA_PAGES, True) for cat in EXTRA_CATEGORIES)
        for cat, page_cap, req_olive in cats:
            cat_complete = False
            for page in range(1, page_cap + 1):
                url = town_url(region_key, town, page, category=cat)
                pause()
                try:
                    html = fetch(url)
                except ResourceBlocked as blocked:
                    summary['stopped'] = str(blocked)
                    break
                except TransientToolError as error:
                    summary['stopped'] = f'{town} {cat} p{page}: {error}'
                    break
                try:
                    parsed = parse_search(
                        html,
                        page=page,
                        min_area_m2=spec['min_area_m2'],
                        max_price_tl=spec['max_price_tl'],
                        require_olive=req_olive,
                    )
                except ResourceBlocked as blocked:
                    summary['stopped'] = str(blocked)
                    break
                pages += 1
                new_cards = [c for c in parsed['cards'] if c['listing_id'] not in seen]
                matched += len(new_cards)
                summary['cards_matched'] += len(new_cards)
                for card in new_cards:
                    seen.add(card['listing_id'])
                    cards_by_id[card['listing_id']] = card
                if new_cards:
                    for lid in regions.remember_cards(db, region_key, town, new_cards, now()):
                        if lid not in wanted:
                            wanted.append(lid)
                if not parsed['has_more']:
                    cat_complete = True
                    break
            if summary['stopped']:
                complete = False
                break
            if cat == 'zeytinlik' and not cat_complete:
                complete = False
        gone_here = regions.mark_gone(db, region_key, town, seen, prefix=PREFIX) if complete and not summary['stopped'] else 0
        summary['gone'] += gone_here
        summary['towns'][town] = {'pages': pages, 'cards': matched, **({'gone': gone_here} if gone_here else {})}
        if summary['stopped']:
            break

    summary['details_wanted'] = len(wanted)
    if read_details and not summary['stopped']:
        for lid in wanted[:max_details]:
            card = cards_by_id.get(lid)
            if not card or not card.get('url'):
                continue
            pause()
            try:
                html = fetch(card['url'])
                detail = parse_detail(html, card)
            except ResourceBlocked as blocked:
                summary['stopped'] = str(blocked)
                break
            except TransientToolError as error:
                summary['stopped'] = f'detail {lid}: {error}'
                break
            if detail is None:
                continue
            if detail.get('unavailable'):
                db.execute('UPDATE region_listings SET gone=1, detail_at=? WHERE region=? AND listing_id=?', (now(), region_key, lid))
                summary['gone'] += 1
            else:
                db.execute(
                    'UPDATE region_listings SET detail=?, detail_at=?, gone=0 WHERE region=? AND listing_id=?',
                    (json.dumps(detail, ensure_ascii=False), now(), region_key, lid),
                )
                summary['details_read'] += 1
            db.commit()
    return summary


def scan(region_key, *, db=None, fetch=None, sleep=time.sleep, delay=DEFAULT_DELAY, towns=None,
         read_details=True, max_details=120, include_land=True, now=time.time):
    """Read Hepsiemlak olive-grove pages (and tarla/arsa olive-titled pages in core towns) for the region, then details of new/changed cards.
    Uses a background tab in Chrome when `fetch` is None. Stops immediately on 401/403/429/CAPTCHA."""
    db = db or regions.region_db()
    if fetch is not None:
        return _scan_with(region_key, db, fetch, sleep, delay, towns, read_details, max_details, include_land, now)
    with BrowserSession() as browser:
        return _scan_with(region_key, db, browser.fetch, sleep, delay, towns, read_details, max_details, include_land, now)
