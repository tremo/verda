"""Searches outside Datça (the first: Latmos olive groves), kept apart from the Datça flow by construction.

The Datça pipeline reads `sahibinden.search` / `sahibinden.read_listing` observations and listing-linked records. A region search uses its own tools
(`region.search`, `region.read_listing`), its read arguments name the listing `ilan` (never `listing_id`), so its records are never linked to a
listing: no Datça rank, comparable, signal, brief, research task or seller message ever sees them. The browser, its single tab, its pace and its
stop rules are shared: a security check stops both, as it should for one account.

Read-only. What is derived from the reads (official area, elevation, slope) is kept in the region tables (`region_*`) of the agency store;
until 6 Dec 2026 they lived in a file of their own (`.local/regions.sqlite`).
"""
import json
import re
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlencode, urlparse

PAGE_SIZE = 20
MAX_PAGES = 30

# One entry per search. `towns`: the site's own result paths, the only ones a region search may open; the order is the scan order.
REGIONS = {
    'latmos': {
        'label': 'Muğla-Aydın zeytinlikleri',
        'towns': {
            'milas': '/satilik-arsa/mugla-milas',
            'karpuzlu': '/satilik-arsa/aydin-karpuzlu',
            'cine': '/satilik-arsa/aydin-cine',
            'kocarli': '/satilik-arsa/aydin-kocarli',
            'soke': '/satilik-arsa/aydin-soke',
            'bozdogan': '/satilik-arsa/aydin-bozdogan',
            'yenipazar': '/satilik-arsa/aydin-yenipazar',
            'karacasu': '/satilik-arsa/aydin-karacasu',
            'germencik': '/satilik-arsa/aydin-germencik',
            'incirliova': '/satilik-arsa/aydin-incirliova',
            'efeler': '/satilik-arsa/aydin-efeler',
            'kosk': '/satilik-arsa/aydin-kosk',
            'sultanhisar': '/satilik-arsa/aydin-sultanhisar',
            'nazilli': '/satilik-arsa/aydin-nazilli',
            'kuyucak': '/satilik-arsa/aydin-kuyucak',
            'buharkent': '/satilik-arsa/aydin-buharkent',
            'mentese': '/satilik-arsa/mugla-mentese',
            'seydikemer': '/satilik-arsa/mugla-seydikemer',
            'koycegiz': '/satilik-arsa/mugla-koycegiz',
            'kavaklidere': '/satilik-arsa/mugla-kavaklidere',
        },
        # TKGM's administrative names for each town (province, district): the parcel lookup asks for them by exact name
        'admin': {'milas': ('Muğla', 'Milas'), 'karpuzlu': ('Aydın', 'Karpuzlu'), 'cine': ('Aydın', 'Çine'),
                  'kocarli': ('Aydın', 'Koçarlı'), 'soke': ('Aydın', 'Söke'), 'bozdogan': ('Aydın', 'Bozdoğan'),
                  'yenipazar': ('Aydın', 'Yenipazar'), 'karacasu': ('Aydın', 'Karacasu'),
                  'germencik': ('Aydın', 'Germencik'), 'incirliova': ('Aydın', 'İncirliova'), 'efeler': ('Aydın', 'Efeler'),
                  'kosk': ('Aydın', 'Köşk'), 'sultanhisar': ('Aydın', 'Sultanhisar'), 'nazilli': ('Aydın', 'Nazilli'),
                  'kuyucak': ('Aydın', 'Kuyucak'), 'buharkent': ('Aydın', 'Buharkent'),
                  'mentese': ('Muğla', 'Menteşe'), 'seydikemer': ('Muğla', 'Seydikemer'),
                  'koycegiz': ('Muğla', 'Köyceğiz'), 'kavaklidere': ('Muğla', 'Kavaklıdere')},
        'max_price_tl': 9_000_000,
        'min_area_m2': 20_000,
        'elevation_m': (200, 650),          # memecik quality + 2030-2050 heat-buffer band; 150-750 still counts in part
        'elevation_soft_m': (150, 750),
        'bbox': '27.10,36.45,29.60,38.15',  # lon/lat box of the twenty towns (incl. northern Aydın Dağları), for the ministry's sit layer (says.region_check)
    },
}


def region(key):
    if key not in REGIONS:
        raise ValueError('Unknown region')
    return REGIONS[key]


def allowed_paths():
    return {path for spec in REGIONS.values() for path in spec['towns'].values()}


def search_url(args):
    """The result page a region.search job opens: only a configured town path with the region's own filters."""
    spec = region(args['region'])
    if args['town'] not in spec['towns']:
        raise ValueError('Unknown town')
    filters = {'price_max': spec['max_price_tl'], 'a507_min': spec['min_area_m2']}
    if args.get('sort') == 'newest':
        filters['sorting'] = 'date_desc'
    page = args.get('page', 1)
    if page > 1:
        filters['pagingOffset'] = (page - 1) * PAGE_SIZE
    return 'https://www.sahibinden.com' + spec['towns'][args['town']] + '?' + urlencode(filters)


def filters_of(args):
    spec = region(args['region'])
    return {'max_price_tl': spec['max_price_tl'], 'min_area_m2': spec['min_area_m2']}


def search_path_ok(url, args):
    spec = region(args['region'])
    return urlparse(url).path.rstrip('/') == spec['towns'].get(args['town'], '//')


def known_url(store, listing_id):
    """The detail address a region search card showed for this listing; None when no region search saw it (never a composed address)."""
    from verda.agency.browser import Listing
    if not re.fullmatch(r'\d{8,14}', str(listing_id or '')):
        return None
    with store.transaction() as con:
        for row in con.execute("SELECT payload FROM observations WHERE mode='local' AND tool='region.search' AND payload LIKE ? ORDER BY captured_at DESC, id DESC",
                               ('%' + listing_id + '%',)):
            for item in json.loads(row['payload']).get('listings', []):
                if item.get('listing_id') == listing_id and item.get('url'):
                    return Listing.model_validate({k: item[k] for k in ('listing_id', 'title', 'url')}).url
    return None


# ---- the region's own store ------------------------------------------------------------------------------------------------------------

AGENCY_DB = Path('.local/agency.sqlite')
OLD_DB = 'regions.sqlite'            # the olive channel's own file until 6 Dec 2026; moved into the agency store, kept as `.moved` beside it
TABLES = ('region_listings', 'region_prices', 'region_scans', 'region_decisions')


def region_db(path=None):
    """The region tables, in the agency store since 6 Dec 2026 (owner: one database, the same decisions and the same dashboard card for every
    search). Autocommit: each statement takes the write lock only for itself, so a region round that reads a source between two writes never
    keeps the Datça services waiting."""
    path = Path(path or AGENCY_DB)
    con = sqlite3.connect(path, timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute('''CREATE TABLE IF NOT EXISTS region_listings(region TEXT NOT NULL, listing_id TEXT NOT NULL, town TEXT, card TEXT, detail TEXT,
                   first_seen REAL, last_seen REAL, detail_at REAL, gone INTEGER NOT NULL DEFAULT 0, land TEXT, land_at REAL,
                   PRIMARY KEY(region, listing_id))''')
    con.execute('''CREATE TABLE IF NOT EXISTS region_prices(region TEXT NOT NULL, listing_id TEXT NOT NULL, at REAL NOT NULL, price_tl REAL NOT NULL,
                   PRIMARY KEY(region, listing_id, at))''')
    columns = {row[1] for row in con.execute('PRAGMA table_info(region_listings)')}
    for column, kind in (('score', 'TEXT'), ('score_at', 'REAL')):
        if column not in columns:
            con.execute(f'ALTER TABLE region_listings ADD COLUMN {column} {kind}')
    con.execute('''CREATE TABLE IF NOT EXISTS region_scans(id TEXT PRIMARY KEY, region TEXT NOT NULL, started_at REAL, finished_at REAL, summary TEXT)''')
    # The owner's word on a listing from the dashboard (★ Kısa liste / ☆ Belki / Ele), the same three as on a Datça listing. 'excluded' takes the
    # listing off the report and the board's default view; the score is still kept.
    con.execute('''CREATE TABLE IF NOT EXISTS region_decisions(region TEXT NOT NULL, listing_id TEXT NOT NULL, decision TEXT NOT NULL, at TEXT,
                   recorded_at REAL NOT NULL, PRIMARY KEY(region, listing_id))''')
    _move_old_store(con, path)
    return con


def _move_old_store(con, path):
    """Once: the rows of the old `regions.sqlite` beside the agency store are copied in, in one transaction, and the old file is renamed
    `.moved` (kept, never deleted). Nothing happens when there is no old file or the tables already hold rows."""
    old = Path(path).parent / OLD_DB
    if old.resolve() == Path(path).resolve() or not old.exists():
        return
    con.execute('ATTACH DATABASE ? AS old', (str(old),))           # not allowed inside a transaction
    try:
        con.execute('BEGIN IMMEDIATE')
        try:
            if con.execute('SELECT 1 FROM main.region_listings LIMIT 1').fetchone() is None:
                for table, source in zip(TABLES, ('listings', 'prices', 'scans', 'decisions')):
                    if con.execute('SELECT 1 FROM old.sqlite_master WHERE name=?', (source,)).fetchone() is None:
                        continue
                    names = ','.join(r[1] for r in con.execute(f'PRAGMA old.table_info({source})'))
                    con.execute(f'INSERT OR IGNORE INTO main.{table}({names}) SELECT {names} FROM old.{source}')
            con.execute('COMMIT')
        except BaseException:
            con.execute('ROLLBACK')
            raise
    finally:
        con.execute('DETACH DATABASE old')
    for suffix in ('', '-wal', '-shm'):
        part = old.with_name(OLD_DB + suffix)
        if part.exists():
            part.rename(old.with_name(OLD_DB + '.moved' + suffix))


def region_of(db, listing_id):
    """The region a listing id belongs to in the region store, else None (a Datça listing, or one never seen)."""
    row = db.execute('SELECT region FROM region_listings WHERE listing_id=? LIMIT 1', (str(listing_id),)).fetchone()
    return row['region'] if row else None


def set_decision(db, region_key, listing_id, decision, at, now):
    """'' takes the decision back. -> True when something changed."""
    old = db.execute('SELECT decision, at FROM region_decisions WHERE region=? AND listing_id=?', (region_key, str(listing_id))).fetchone()
    if not decision:
        if old is None:
            return False
        db.execute('DELETE FROM region_decisions WHERE region=? AND listing_id=?', (region_key, str(listing_id)))
        return True
    if old is not None and old['decision'] == decision and old['at'] == at:
        return False
    db.execute('INSERT INTO region_decisions(region, listing_id, decision, at, recorded_at) VALUES(?,?,?,?,?) '
               'ON CONFLICT(region, listing_id) DO UPDATE SET decision=excluded.decision, at=excluded.at, recorded_at=excluded.recorded_at',
               (region_key, str(listing_id), decision, at, now))
    return True


def decisions(db, region_key):
    """{listing_id: decision} for one region."""
    return {r['listing_id']: r['decision'] for r in db.execute('SELECT listing_id, decision FROM region_decisions WHERE region=?', (region_key,))}


def remember_cards(db, region_key, town, cards, now):
    """-> ids whose detail should be read: new cards, and cards whose price or area changed since the last read."""
    wanted = []
    for card in cards:
        old = db.execute('SELECT card, detail_at FROM region_listings WHERE region=? AND listing_id=?', (region_key, card['listing_id'])).fetchone()
        before = json.loads(old['card']) if old and old['card'] else None
        if old is None:
            db.execute('INSERT INTO region_listings(region, listing_id, town, card, first_seen, last_seen) VALUES(?,?,?,?,?,?)',
                       (region_key, card['listing_id'], town, json.dumps(card, ensure_ascii=False), now, now))
        else:
            db.execute('UPDATE region_listings SET card=?, last_seen=?, town=?, gone=0 WHERE region=? AND listing_id=?',
                       (json.dumps(card, ensure_ascii=False), now, town, region_key, card['listing_id']))
        if card.get('price_tl'):
            last = db.execute('SELECT price_tl FROM region_prices WHERE region=? AND listing_id=? ORDER BY at DESC LIMIT 1', (region_key, card['listing_id'])).fetchone()
            if not last or last['price_tl'] != card['price_tl']:
                db.execute('INSERT OR IGNORE INTO region_prices VALUES(?,?,?,?)', (region_key, card['listing_id'], now, card['price_tl']))
        changed = before is not None and (before.get('price_tl'), before.get('area_m2')) != (card.get('price_tl'), card.get('area_m2'))
        if old is None or not old['detail_at'] or changed:
            wanted.append(card['listing_id'])
    db.commit()
    return wanted


def mark_gone(db, region_key, town, seen_ids, *, prefix=None):
    """Mark active listings of a completely scanned town that were no longer in its results as gone.
    `prefix=''` touches only unprefixed (Sahibinden) listings; `prefix='ej:'` touches only that source; `None` touches all. -> count marked."""
    seen = set(seen_ids)
    if prefix == '':
        rows = db.execute("SELECT listing_id FROM region_listings WHERE region=? AND town=? AND gone=0 AND listing_id NOT LIKE '%:%'", (region_key, town))
    elif prefix:
        rows = db.execute('SELECT listing_id FROM region_listings WHERE region=? AND town=? AND gone=0 AND listing_id LIKE ?', (region_key, town, prefix + '%'))
    else:
        rows = db.execute('SELECT listing_id FROM region_listings WHERE region=? AND town=? AND gone=0', (region_key, town))
    active = [r['listing_id'] for r in rows]
    missing = [lid for lid in active if lid not in seen]
    for lid in missing:
        db.execute('UPDATE region_listings SET gone=1 WHERE region=? AND listing_id=?', (region_key, lid))
    if missing:
        db.commit()
    return len(missing)


# ---- the scan: submits read jobs; the running services do them (one tab, shared pace and stop rules) -------------------------------------

def _state(store, key):
    with store.transaction() as con:
        row = con.execute('SELECT id, state, reason FROM inbox WHERE request_key=?', (key,)).fetchone()
        return dict(row) if row else None


def _wait(store, key, step, sleep, limit):
    for _ in range(limit):
        step()
        state = _state(store, key)
        if state and state['state'] in {'complete', 'failed', 'blocked', 'uncertain', 'cancelled'}:
            return state
        sleep(1.0)
    return _state(store, key)


def _receipt(store, task_id, tool):
    with store.transaction() as con:
        row = con.execute('SELECT payload FROM observations WHERE task_id=? AND tool=? ORDER BY captured_at DESC LIMIT 1', (task_id, tool)).fetchone()
        return json.loads(row['payload']) if row else None


def scan(store, region_key, *, step=lambda: None, sleep=time.sleep, db=None, scan_id=None, towns=None, read_details=True,
         wait_limit=900, max_details=200, now=time.time):
    """Read every result page of the region's towns, then the details of new and changed cards. Stops at the first job that does not
    complete (a security check, a block, a failure): nothing is tried around it. -> summary dict."""
    spec = region(region_key)
    db = db or region_db()
    scan_id = scan_id or time.strftime('%Y%m%dT%H%M%S')
    started = now()
    db.execute('INSERT OR REPLACE INTO region_scans(id, region, started_at) VALUES(?,?,?)', (scan_id, region_key, started))
    db.commit()
    summary = {'region': region_key, 'scan_id': scan_id, 'towns': {}, 'details_read': 0, 'gone': 0, 'stopped': None}
    wanted = []
    for town in towns or list(spec['towns']):
        pages = cards = 0
        seen, complete = set(), False
        for page in range(1, MAX_PAGES + 1):
            key = f'region:{region_key}:{scan_id}:{town}:p{page}'
            store.submit(agent='region', objective=f'{spec["label"]}: {town} sayfa {page}', request_key=key, executor_tool='region.search',
                         inputs={'region': region_key, 'town': town, 'page': page, 'sort': 'newest'}, priority=8)
            state = _wait(store, key, step, sleep, wait_limit)
            receipt = _receipt(store, state['id'], 'region.search') if state and state['state'] == 'complete' else None
            if receipt is None:
                summary['stopped'] = f'{town} p{page}: ' + ((state or {}).get('reason') or (state or {}).get('state') or 'no_result')
                break
            pages += 1
            cards += len(receipt['listings'])
            seen.update(c['listing_id'] for c in receipt['listings'])
            wanted += [i for i in remember_cards(db, region_key, town, receipt['listings'], now()) if i not in wanted]
            if not receipt['has_more']:
                complete = True
                break
        gone_here = mark_gone(db, region_key, town, seen, prefix='') if complete and not summary['stopped'] else 0
        summary['gone'] += gone_here
        summary['towns'][town] = {'pages': pages, 'cards': cards, **({'gone': gone_here} if gone_here else {})}
        if summary['stopped']:
            break
    if read_details and not summary['stopped']:
        for listing_id in wanted[:max_details]:
            key = f'region:{region_key}:{scan_id}:detail:{listing_id}'
            store.submit(agent='region', objective=f'{spec["label"]}: ilan detayı', request_key=key, executor_tool='region.read_listing',
                         inputs={'region': region_key, 'ilan': listing_id}, priority=8)
            state = _wait(store, key, step, sleep, wait_limit)
            receipt = _receipt(store, state['id'], 'region.read_listing') if state and state['state'] == 'complete' else None
            if receipt is None:
                summary['stopped'] = f'detail {listing_id}: ' + ((state or {}).get('reason') or (state or {}).get('state') or 'no_result')
                break
            if receipt.get('unavailable'):
                db.execute('UPDATE region_listings SET gone=1, detail_at=? WHERE region=? AND listing_id=?', (now(), region_key, listing_id))
                summary['gone'] += 1
            else:
                db.execute('UPDATE region_listings SET detail=?, detail_at=?, gone=0 WHERE region=? AND listing_id=?',
                           (json.dumps(receipt, ensure_ascii=False), now(), region_key, listing_id))
                summary['details_read'] += 1
            db.commit()
    summary['details_wanted'] = len(wanted)
    db.execute('UPDATE region_scans SET finished_at=?, summary=? WHERE id=?', (now(), json.dumps(summary, ensure_ascii=False), scan_id))
    db.commit()
    return summary
