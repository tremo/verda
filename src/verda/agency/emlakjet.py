"""Read-only Emlakjet scanner for the olive-grove channel (agency/regions.py).

Emlakjet serves SSR search and detail pages with schema.org JSON-LD (`RealEstateListing` and `Product`). Each listing is stored in the same
`region_listings` table under `ej:<id>`, so it never collides with Sahibinden's numeric ids and flows through the exact same parcel, terrain,
sit, text-reading, tree-count, nearby, road, ranking and dashboard pipeline.

Read-only. Any 401/403/429 or challenge/CAPTCHA stops the scan immediately; nothing is tried around it.
"""
import json
import re
import time
import urllib.error
import urllib.request

from verda.agency import regions
from verda.agency.registry import ResourceBlocked, TransientToolError

BASE = 'https://www.emlakjet.com'
PREFIX = 'ej:'
MAX_PAGES = 15
DEFAULT_DELAY = 1.2
BLOCKING_CODES = {401, 403, 429}
USER_AGENT = (
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
    'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
)
CAPTCHA_MARKERS = (
    'cf-browser-verification',
    'just a moment',
    'challenges.cloudflare.com',
    'turnstile',
    'g-recaptcha',
    'hcaptcha',
)
_JSONLD = re.compile(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.S | re.I)
_ATTR_MAP = {
    'ada': 'ada no',
    'parsel': 'parsel no',
    'tapu durumu': 'tapu durumu',
    'imar durumu': 'imar durumu',
    'metrekare': 'm²',
    'ilan numarası': 'ilan no',
    'kategori': 'emlak tipi',
    'krediye uygunluk': 'krediye uygunluk',
    'takas': 'takas',
    'kimden': 'kimden',
}


def town_url(region_key, town, page=1):
    """Result page on emlakjet.com for one configured town of the region (olive groves only)."""
    spec = regions.region(region_key)
    if town not in spec['towns']:
        raise ValueError('Unknown town')
    slug = spec['towns'][town].rstrip('/').rsplit('/', 1)[-1]
    url = f'{BASE}/satilik-zeytinlik/{slug}'
    return f'{url}?sayfa={page}' if page > 1 else url


def fetch_html(url, timeout=20.0):
    """Read-only HTTP GET. 401/403/429 or a CAPTCHA/challenge page raises ResourceBlocked; 404 returns None."""
    request = urllib.request.Request(
        url,
        headers={
            'User-Agent': USER_AGENT,
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'tr-TR,tr;q=0.9,en;q=0.5',
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            html = response.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as error:
        if error.code in BLOCKING_CODES:
            raise ResourceBlocked(f'emlakjet_http_{error.code}') from None
        if error.code == 404:
            return None
        raise TransientToolError(f'emlakjet_http_{error.code}') from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise TransientToolError(f'emlakjet_network:{type(error).__name__}') from None
    lower = html.lower()
    if any(marker in lower for marker in CAPTCHA_MARKERS):
        raise ResourceBlocked('emlakjet_captcha')
    return html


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
    """Parse numeric or Turkish-formatted values ('8.618 m²', '56000', 695000) -> float or None."""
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


def _listing_id(url, identifier=None):
    ident = str(identifier or '').strip()
    if ident.isdigit():
        return PREFIX + ident
    match = re.search(r'-(\d{5,14})(?:[/?#]|$)', str(url or ''))
    return PREFIX + match.group(1) if match else None


def _images(raw):
    if isinstance(raw, str) and raw.startswith('http'):
        return [raw]
    if isinstance(raw, list):
        return [u for u in raw if isinstance(u, str) and u.startswith('http')]
    return []


def parse_search(html, *, page=1, min_area_m2=0, max_price_tl=None):
    """Parse one Emlakjet search page -> {'cards': [...], 'total_cards': int, 'has_more': bool}."""
    if not html:
        return {'cards': [], 'total_cards': 0, 'has_more': False}
    cards, seen, total = [], set(), 0
    for node in _jsonld_nodes(html):
        if node.get('@type') != 'RealEstateListing':
            continue
        url = str(node.get('url') or '').strip()
        if not url.startswith(BASE + '/ilan/'):
            continue
        lid = _listing_id(url, (node.get('identifier') or {}).get('value') if isinstance(node.get('identifier'), dict) else None)
        if not lid or lid in seen:
            continue
        seen.add(lid)
        total += 1
        props = {
            str(p.get('name') or '').strip(): p.get('value')
            for p in (node.get('additionalProperty') or [])
            if isinstance(p, dict)
        }
        area = _parse_number(props.get('Metrekare'))
        offers = node.get('offers') if isinstance(node.get('offers'), dict) else {}
        price = _parse_number(offers.get('price'))
        if area is None or area < min_area_m2:
            continue
        if price is None or price <= 0 or (max_price_tl is not None and price > max_price_tl):
            continue
        konum = str(props.get('Konum') or '').strip()
        neighborhood = konum.split(',', 1)[0].strip() if konum else ''
        cards.append({
            'listing_id': lid,
            'source': 'emlakjet',
            'title': str(node.get('name') or '').strip(),
            'url': url,
            'price_tl': price,
            'area_m2': area,
            'neighborhood': neighborhood,
            'listed_at_text': node.get('datePosted'),
            'photos': _images(node.get('image')),
        })
    has_more = total > 0 and bool(re.search(rf'sayfa={page + 1}\b', html))
    return {'cards': cards, 'total_cards': total, 'has_more': has_more}


def parse_detail(html, card):
    """Parse one Emlakjet detail page into Verda's detail dict, {'unavailable': True}, or None."""
    if html is None:
        return {'unavailable': True}
    nodes = _jsonld_nodes(html)
    product = next((n for n in nodes if n.get('@type') == 'Product'), None)
    listing = next((n for n in nodes if n.get('@type') == 'RealEstateListing'), None)
    if product is None and listing is None:
        lower = html.lower()
        if any(phrase in lower for phrase in ('ilan yayında değil', 'ilan bulunamadı', 'yayından kaldırıldı')):
            return {'unavailable': True}
        return None
    main = (listing or {}).get('mainEntity') or {}
    address = main.get('address') or {}
    attributes = {}
    for prop in main.get('additionalProperty') or []:
        if not isinstance(prop, dict):
            continue
        raw_key = str(prop.get('name') or '').replace('İ', 'i').replace('I', 'ı').lower().strip()
        key = _ATTR_MAP.get(raw_key, raw_key)
        val = str(prop.get('value') or '').strip()
        if key and val:
            attributes[key] = val
    ident = (listing or {}).get('identifier')
    if isinstance(ident, dict) and ident.get('value'):
        attributes.setdefault('ilan no', str(ident['value']).strip())
    if (listing or {}).get('datePosted'):
        attributes.setdefault('ilan tarihi', str(listing['datePosted']).strip())
    offers = (product or listing or {}).get('offers')
    offers = offers if isinstance(offers, dict) else {}
    floor = main.get('floorSize') if isinstance(main.get('floorSize'), dict) else {}
    area = _parse_number(floor.get('value')) or _parse_number(attributes.get('m²')) or card.get('area_m2')
    price = _parse_number(offers.get('price')) or card.get('price_tl')
    photos = _images((listing or {}).get('image')) or _images((product or {}).get('image')) or list(card.get('photos') or [])
    neighborhood = str(address.get('streetAddress') or card.get('neighborhood') or '').strip()
    return {
        'listing_id': card['listing_id'],
        'source': 'emlakjet',
        'url': card.get('url') or (listing or product or {}).get('url'),
        'title': str((product or listing or {}).get('name') or card.get('title') or '').strip(),
        'price_tl': price,
        'area_m2': area,
        'neighborhood': neighborhood,
        'description': str((product or {}).get('description') or '').strip(),
        'attributes': attributes,
        'photos': photos,
        'date_posted': (listing or {}).get('datePosted'),
        'date_modified': (listing or {}).get('dateModified'),
    }


def scan(region_key, *, db=None, fetch=fetch_html, sleep=time.sleep, delay=DEFAULT_DELAY, towns=None,
         read_details=True, max_details=120, now=time.time):
    """Read Emlakjet olive-grove pages for every town of the region, then details of new/changed cards.
    Stops immediately on a block (401/403/429/CAPTCHA). -> summary dict."""
    spec = regions.region(region_key)
    db = db or regions.region_db()
    summary = {
        'region': region_key,
        'source': 'emlakjet',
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
        seen, complete = set(), False
        for page in range(1, MAX_PAGES + 1):
            url = town_url(region_key, town, page)
            pause()
            try:
                html = fetch(url)
            except ResourceBlocked as blocked:
                summary['stopped'] = str(blocked)
                break
            except TransientToolError as error:
                summary['stopped'] = f'{town} p{page}: {error}'
                break
            parsed = parse_search(
                html,
                page=page,
                min_area_m2=spec['min_area_m2'],
                max_price_tl=spec['max_price_tl'],
            )
            pages += 1
            matched += len(parsed['cards'])
            summary['cards_matched'] += len(parsed['cards'])
            for card in parsed['cards']:
                seen.add(card['listing_id'])
                cards_by_id[card['listing_id']] = card
            if parsed['cards']:
                for lid in regions.remember_cards(db, region_key, town, parsed['cards'], now()):
                    if lid not in wanted:
                        wanted.append(lid)
            if not parsed['has_more']:
                complete = True
                break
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
            except ResourceBlocked as blocked:
                summary['stopped'] = str(blocked)
                break
            except TransientToolError as error:
                summary['stopped'] = f'detail {lid}: {error}'
                break
            detail = parse_detail(html, card)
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
