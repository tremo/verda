"""Local entry points. Starting the API does not silently start a model worker."""
import json
import time
import sqlite3
from pathlib import Path
from uuid import uuid4

from verda.agency.engine import AgentEngine, default_registry
from verda.agency.registry import AgencyConfig
from verda.agency.store import AgencyStore


def add_commands(parser, commands):
    parser.add_argument('--agency-db', type=Path, default=Path('.local/agency.sqlite'))
    parser.add_argument('--agency-config', type=Path)
    parser.add_argument('--supervisor-agent', default='manager', help='Supervisor agent key; empty string disables root result routing')
    commands.add_parser('agency-init')
    commands.add_parser('agency-status')
    status = commands.add_parser('agency-facts-status')
    status.add_argument('listing_id')
    status.add_argument('--synthetic', action='store_true')
    backfill = commands.add_parser('agency-facts-backfill')
    backfill.add_argument('--synthetic', action='store_true')
    propose = commands.add_parser('agency-facts-propose')
    propose.add_argument('listing_id'); propose.add_argument('observation_id'); propose.add_argument('field')
    propose.add_argument('value', help='JSON value')
    propose.add_argument('--source-ref'); propose.add_argument('--quote')
    propose.add_argument('--subject', default='this_parcel', choices=['this_parcel', 'neighbor', 'unclear'])
    propose.add_argument('--proposer', default='llm:manual', help='must start with llm:')
    decide = commands.add_parser('agency-facts-decide')
    decide.add_argument('listing_id')
    decide.add_argument('field')
    decide.add_argument('value', help='JSON value, e.g. true, 8000000, "none"')
    decide.add_argument('--note', required=True)
    retract = commands.add_parser('agency-facts-retract', help='Take back one accepted claim that should not stand; it stays in the log with the reason')
    retract.add_argument('claim_id')
    retract.add_argument('--note', required=True)
    resolve_review = commands.add_parser('agency-facts-resolve')
    resolve_review.add_argument('claim_id')
    resolve_review.add_argument('--note', required=True)
    verdict = resolve_review.add_mutually_exclusive_group(required=True)
    verdict.add_argument('--accept', action='store_true')
    verdict.add_argument('--reject', action='store_true')
    browser = commands.add_parser('agency-browser')
    browser.add_argument('action', choices=['attach','detach','claim','finish','status','select'])
    browser.add_argument('--driver', choices=['codex','jev'], default='codex')
    browser.add_argument('--worker', default='codex-chrome')
    browser.add_argument('--file', type=Path)
    jev = commands.add_parser('agency-jev-worker')
    jev.add_argument('--env-file', type=Path)
    jev.add_argument('--continuous', action='store_true')
    jev.add_argument('--no-launch', action='store_true', help='Do not open Chrome or attach; only use an already connected browser')
    jev.add_argument('--visible', action='store_true', help='Plain foreground tab in your own Chrome; waits for a human to pass a security check')
    subscription=commands.add_parser('agency-subscription')
    subscription.add_argument('file',type=Path)
    resolve=commands.add_parser('agency-source-resume')
    resolve.add_argument('incident_id')
    resolve.add_argument('--note',required=True)
    publish = commands.add_parser('agency-publish-firestore', help="Publish v2's listing overlay to the private Firestore the dashboard reads")
    publish.add_argument('--dry-run', action='store_true', help='Only count what would be written')
    publish.add_argument('--every', type=int, default=0, help='Repeat every N seconds (a service); 0 runs once')
    retry = commands.add_parser('agency-records-retry')
    retry.add_argument('delivery_id')
    demo = commands.add_parser('agency-demo')
    demo.add_argument('--request-key', default=None)
    demo.add_argument('--max-steps', type=int, default=12)
    submit = commands.add_parser('agency-submit')
    submit.add_argument('agent')
    submit.add_argument('objective')
    submit.add_argument('--inputs', type=Path)
    submit.add_argument('--listing-ref')
    submit.add_argument('--tool', help='Execute this granted tool directly, without model calls')
    submit.add_argument('--priority', type=int, default=50)
    submit.add_argument('--request-key', required=True)
    worker = commands.add_parser('agency-worker')
    worker.add_argument('--mode', choices=['local'], default='local')
    worker.add_argument('--max-steps', type=int, default=1)
    worker.add_argument('--continuous', action='store_true')
    scan = commands.add_parser('agency-scan')
    scan.add_argument('--mode', choices=['daily', 'full'], default='daily')
    scan.add_argument('--env-file', type=Path)
    scan.add_argument('--no-details', action='store_true', help='Walk the result pages only; read no listing detail')
    region_scan = commands.add_parser('agency-region-scan', help='Read-only scan of a search outside Datça; the running services do the reads')
    region_scan.add_argument('--region', choices=['latmos'], default='latmos')
    region_scan.add_argument('--town', action='append', help='Only these towns (repeatable)')
    region_scan.add_argument('--no-details', action='store_true')
    region_ej = commands.add_parser('agency-region-emlakjet', help='Read-only Emlakjet olive-grove scan for a region (stored under ej:<id>)')
    region_ej.add_argument('--region', choices=['latmos'], default='latmos')
    region_ej.add_argument('--town', action='append', help='Only these towns (repeatable)')
    region_ej.add_argument('--no-details', action='store_true')
    region_ej.add_argument('--limit', type=int, default=120, help='Maximum detail pages to read in one run')
    region_he = commands.add_parser('agency-region-hepsiemlak', help='Read-only Hepsiemlak olive-grove scan via Chrome background tab (stored under he:<id>)')
    region_he.add_argument('--region', choices=['latmos'], default='latmos')
    region_he.add_argument('--town', action='append', help='Only these towns (repeatable)')
    region_he.add_argument('--no-details', action='store_true')
    region_he.add_argument('--limit', type=int, default=120, help='Maximum detail pages to read in one run')
    says_login = commands.add_parser('agency-says-login', help="Open the ministry's sit map through e-Devlet, read the whole layer now and renew both copies")
    says_login.add_argument('--resume', action='store_true', help='When it works, reopen a stopped sit source')
    enrich = commands.add_parser('agency-region-enrich', help="TKGM parcel and terrain for a region's listings (region store only)")
    enrich.add_argument('--region', choices=['latmos'], default='latmos')
    enrich.add_argument('--limit', type=int)
    road = commands.add_parser('agency-region-road', help="Cadastral road frontage of a region's parcels from TKGM neighbours (slow, paced)")
    road.add_argument('--region', choices=['latmos'], default='latmos')
    road.add_argument('--limit', type=int)
    road.add_argument('--no-road', metavar='LISTING', help="The owner's word that this listing's parcel has no road; asks TKGM nothing")
    said = commands.add_parser('agency-region-read', help="The model reads each listing's text for tree count, variety, road, water and ada/parsel (quotes kept)")
    said.add_argument('--region', choices=['latmos'], default='latmos')
    said.add_argument('--limit', type=int)
    said.add_argument('--source', choices=['sahibinden', 'emlakjet', 'hepsiemlak'])
    reg_photos = commands.add_parser('agency-region-photos', help="Vision review of listing photos (tree age/health, terrain, map-screenshot ada/parsel)")
    reg_photos.add_argument('--region', choices=['latmos'], default='latmos')
    reg_photos.add_argument('--limit', type=int, default=20)
    reg_photos.add_argument('--source', choices=['sahibinden', 'emlakjet', 'hepsiemlak'])
    reg_photos.add_argument('--again', action='store_true')
    rank = commands.add_parser('agency-region-rank', help="Score a region's olive-grove listings (2041-2050 climate, land, price, deed, sit); prints best first")
    rank.add_argument('--region', choices=['latmos'], default='latmos')
    rank.add_argument('--top', type=int, default=15)
    rank.add_argument('--refresh', action='store_true', help='First enrich new listings and check them against the sit layer')
    rank.add_argument('--json', action='store_true')
    rank.add_argument('--resume-climate', action='store_true', help="The owner's yes after Open-Meteo said slow down: ask it again (paced)")
    daily = commands.add_parser('agency-region-daily', help="The olive channel's daily round (scan, parcels, sit, texts, a few road checks, rank); uses a source only when Datça has it free")
    daily.add_argument('--region', choices=['latmos'], default='latmos')
    daily.add_argument('--road', type=int, help='Road checks this round (default: all; 0 = none)')
    daily.add_argument('--resume', action='append', choices=['tkgm', 'says', 'sahibinden', 'emlakjet', 'hepsiemlak', 'esri', 'overpass'], help="The owner's yes: lift this channel's own stop on a source")
    daily.add_argument('--no-wait', action='store_true', help='Do not wait for the Mac to be unlocked when a login is still needed for the rest')
    daily.add_argument('--rest', action='store_true', help='Only what needs a login: parcels, sit, roads and the ranking (no listing scan)')
    region_trees = commands.add_parser('agency-region-trees', help="Count the tree crowns of a region's parcels from Esri satellite imagery (information, no points)")
    region_trees.add_argument('--region', choices=['latmos'], default='latmos')
    region_trees.add_argument('--top', type=int, help='Only the best N of the last ranking, in that order')
    region_trees.add_argument('--limit', type=int, default=None)
    region_trees.add_argument('--again', action='store_true', help='Count again parcels already counted')
    region_near = commands.add_parser('agency-region-nearby', help='Measure each parcel against mapped quarries and wind turbines (OpenStreetMap; warnings, no points)')
    region_near.add_argument('--region', choices=['latmos'], default='latmos')
    region_near.add_argument('--again', action='store_true', help='Measure again parcels already measured')
    region_sit = commands.add_parser('agency-region-sit', help="Check a region's listings against the ministry's sit layer (renewed through e-Devlet when it is a day old)")
    region_sit.add_argument('--region', choices=['latmos'], default='latmos')
    sync = commands.add_parser('agency-inbox-sync')
    sync.add_argument('--env-file', type=Path)
    telegram = commands.add_parser('agency-telegram', help='Verda over Telegram: answers the one paired chat (outbound connection only)')
    telegram.add_argument('--env-file', type=Path, help='File with the VERDA_TELEGRAM_TOKEN line; the owner fills it in')
    telegram.add_argument('--continuous', action='store_true')
    telegram_pair = commands.add_parser('agency-telegram-pair', help='Confirm the code the bot showed, so that chat becomes the one Verda answers')
    telegram_pair.add_argument('code', nargs='?')
    telegram_pair.add_argument('--forget', action='store_true', help='End the pairing: the bot answers nobody until a new code is confirmed')
    trigger = commands.add_parser('agency-trigger')
    trigger.add_argument('file', type=Path)
    event = commands.add_parser('agency-event')
    event.add_argument('event_type')
    event.add_argument('file', type=Path)
    event.add_argument('--request-key', required=True)


FEEDBACK_EVERY_ROUNDS = 3          # the dashboard's corrections are read every third round (15 min): one read per feedback document each time


def run(args):
    config = AgencyConfig.load(args.agency_config)
    store = AgencyStore(args.agency_db, config, supervisor_agent=args.supervisor_agent or None)
    store.initialize()
    if args.database.startswith('sqlite:///'):
        store.archive_path = Path(args.database[len('sqlite:///'):])
    command = args.command
    if command == 'agency-inbox-sync':
        from verda.agency.inbox import run_sync
        from verda.agency.jev import run_worker
        sync_engine = AgentEngine(store, default_registry(config, store))
        def sync_step():
            store.tick()
            sync_engine.step(mode='local')
            run_worker(store, env_file=args.env_file, visible=True, launch=False)
        try:
            return run_sync(store, step=sync_step)
        finally:
            sync_engine.close()
    if command == 'agency-says-login':
        return says_login(store, resume=args.resume)
    if command == 'agency-region-sit':
        from verda.agency import says
        result = says.region_check(args.region, also=says.layer_path(store))
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 0
    if command == 'agency-region-enrich':
        from verda.agency import olive
        print(json.dumps(olive.enrich(args.region, limit=args.limit), ensure_ascii=False))
        return 0
    if command == 'agency-region-road':
        from verda.agency import olive
        if args.no_road:
            found = olive.owner_no_road(args.region, args.no_road)
            print(f'{args.no_road}: yol yok diye yazıldı.' if found else f'{args.no_road}: parseli bilinen böyle bir ilan yok.')
            return 0 if found else 1
        if olive.slow_road_run(Path('.local') / 'road55.lock'):      # two at once would double TKGM's pace
            print('Yavaş yol taraması zaten çalışıyor; bu komut atlandı.')
            return 0
        print(json.dumps(olive.road(args.region, limit=args.limit, lease=olive.tkgm_lease(store), login=True), ensure_ascii=False))
        return 0
    if command == 'agency-region-read':
        from verda.agency import olive, regions
        print(json.dumps(olive.read_texts(args.region, db=regions.region_db(store.path), limit=args.limit, source=args.source), ensure_ascii=False))
        return 0
    if command == 'agency-region-photos':
        from verda.agency import olive_photos, regions
        print(json.dumps(olive_photos.run(args.region, db=regions.region_db(store.path), limit=args.limit, source=args.source, again=args.again), ensure_ascii=False))
        return 0
    if command == 'agency-region-rank':
        return region_rank(args)
    if command == 'agency-region-trees':
        from verda.agency import olive, regions, trees
        ids = None
        if args.top:
            with store.read() as con:
                ids = [r['id'] for r in olive.board(args.region, db=con)['rows'][:args.top]]
        result = trees.run(args.region, store, db=regions.region_db(), limit=args.limit, ids=ids, again=args.again)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if not result.get('stopped') else 2
    if command == 'agency-region-nearby':
        from verda.agency import nearby, regions
        result = nearby.run(args.region, store, db=regions.region_db(), again=args.again)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if not result.get('stopped') else 2
    if command == 'agency-region-daily':
        return region_daily(store, args)
    if command == 'agency-region-scan':
        from verda.agency import regions
        # Only submits and waits: the agency and browser services already running do the reads, one at a time, in Verda's own tab.
        return regions.scan(store, args.region, towns=args.town, read_details=not args.no_details)
    if command == 'agency-region-emlakjet':
        from verda.agency import emlakjet, regions
        return emlakjet.scan(args.region, db=regions.region_db(store.path), towns=args.town,
                             read_details=not args.no_details, max_details=args.limit)
    if command == 'agency-region-hepsiemlak':
        from verda.agency import hepsiemlak, regions
        return hepsiemlak.scan(args.region, db=regions.region_db(store.path), towns=args.town,
                               read_details=not args.no_details, max_details=args.limit)
    if command == 'agency-scan':
        from verda.agency.discovery import run_scan
        from verda.agency.jev import run_worker
        scan_engine = AgentEngine(store, default_registry(config, store))
        def step():
            store.tick()
            scan_engine.step(mode='local')
            run_worker(store, env_file=args.env_file, visible=True, launch=False)
        try:
            return run_scan(store, mode=args.mode, step=step, read_details=not args.no_details)
        finally:
            scan_engine.close()
    if command == 'agency-jev-worker':
        from verda.agency.jev import run_worker
        return run_worker(store, env_file=args.env_file, continuous=args.continuous, visible=args.visible, launch=not args.no_launch)
    if command == 'agency-browser':
        from verda.agency.browser import BrowserBridge
        bridge = BrowserBridge(store)
        if args.action == 'attach':
            if args.driver != 'codex':
                raise ValueError('Jev bağlantısını agency-jev-worker doğrular; elle bağlı işaretlenemez.')
            bridge.attach(args.worker)
        elif args.action == 'select':
            bridge.select(args.driver)
        elif args.action == 'detach':
            bridge.detach(args.worker)
        elif args.action == 'claim':
            return bridge.claim(args.worker)
        elif args.action == 'finish':
            if not args.file:
                raise ValueError('Receipt file required')
            bridge.finish(worker=args.worker, **json.loads(args.file.read_text()))
        return bridge.overview()
    if command == 'agency-init':
        return {'initialized': True, 'agents': len(config.agents), 'tools': len(config.tools)}
    if command == 'agency-subscription':
        store.register_subscription(**json.loads(args.file.read_text()))
        return {'registered':True}
    if command == 'agency-publish-firestore':
        import time as _time
        from verda.publish.firestore import Firestore
        from verda.publish.sync import sync
        from verda.publish.sync import record_status
        firestore = Firestore()
        rounds, backoff = 0, 0
        while True:
            try:
                result = sync(store, firestore, dry_run=args.dry_run)
                if not args.dry_run and rounds % FEEDBACK_EVERY_ROUNDS == 0:
                    from verda.publish.feedback import import_feedback
                    result.update(import_feedback(store, firestore))               # the owner's corrections on the dashboard flow back as user facts
                backoff = 0
            except Exception as error:                      # one failed round never stops the service; it is retried later
                result = {'error': type(error).__name__ + ':' + str(error)[:80]}
                # 429 is Firestore saying "too much" (the daily free quota): slow down, doubling the wait up to an hour, never hammer it.
                backoff = min(3600, max(args.every, backoff * 2)) if 'firestore_http_429' in result['error'] else 0
            rounds += 1
            if not args.every:
                return result
            if not args.dry_run:
                record_status(store, result, wait=backoff or args.every)
            print(json.dumps({**result, **({'backoff_seconds': backoff} if backoff else {})}, ensure_ascii=False), flush=True)
            _time.sleep(backoff or args.every)
    if command == 'agency-telegram':
        from verda.agency import telegram
        return telegram.run(store, env_file=args.env_file or telegram.DEFAULT_ENV, continuous=args.continuous)
    if command == 'agency-telegram-pair':
        from verda.agency import telegram
        if args.forget:
            return {'forgotten': telegram.forget(store)}
        if not args.code:
            raise ValueError('Code required (the bot shows it when you send /start)')
        name = telegram.pair(store, args.code)
        return {'paired': name is not None, **({'chat': name} if name else {'reason': 'wrong_or_expired_code'})}
    if command == 'agency-source-resume':
        store.resolve_source(args.incident_id,args.note)
        return {'resolved':args.incident_id}
    if command == 'agency-status':
        return store.overview()
    if command == 'agency-facts-status':
        from verda.agency.research import fact_status
        return fact_status(store, args.listing_id, mode='synthetic' if args.synthetic else 'local')
    if command == 'agency-facts-backfill':
        with store.transaction() as con:
            return store.facts.backfill(con, 'synthetic' if args.synthetic else 'local', time.time())
    if command == 'agency-facts-propose':
        from verda.agency.research import fact_propose
        if not args.proposer.startswith('llm:'):
            raise ValueError('Proposer must start with llm:')
        return fact_propose(store, {'listing_id': args.listing_id, 'observation_id': args.observation_id, 'field': args.field,
                                    'value': json.loads(args.value), 'source_ref': args.source_ref, 'quote': args.quote,
                                    'subject': args.subject}, mode='local', task_id='', proposer=args.proposer)
    if command == 'agency-facts-decide':
        with store.transaction() as con:
            return store.facts.decide(con, args.listing_id, 'local', args.field, json.loads(args.value), args.note, time.time())
    if command == 'agency-facts-retract':
        with store.transaction() as con:
            return store.facts.retract(con, args.claim_id, args.note, time.time())
    if command == 'agency-facts-resolve':
        with store.transaction() as con:
            return store.facts.resolve_review(con, args.claim_id, accepted=args.accept, note=args.note, now=time.time())
    if command == 'agency-records-retry':
        store.retry_record_delivery(args.delivery_id)
        return {'delivery_id': args.delivery_id, 'state': 'pending'}
    if command == 'agency-submit':
        return {'task_id': store.submit(agent=args.agent, objective=args.objective,
                inputs=json.loads(args.inputs.read_text()) if args.inputs else {}, request_key=args.request_key,
                priority=args.priority, listing_ref=args.listing_ref, executor_tool=args.tool)}
    if command == 'agency-trigger':
        from datetime import datetime
        registered = []
        loaded = json.loads(args.file.read_text())
        for data in (loaded if isinstance(loaded, list) else [loaded]):
            if isinstance(data.get('next_at'), str):      # an ISO time with its offset, e.g. 2026-10-09T09:00:00+03:00
                data = {**data, 'next_at': datetime.fromisoformat(data['next_at']).timestamp()}
            store.register_trigger(**data)
            registered.append(data['key'])
        return {'registered': registered}
    if command == 'agency-event':
        return {'tasks': store.publish(args.request_key, args.event_type, json.loads(args.file.read_text()))}
    if command == 'agency-demo':
        from verda.agency.demo import synthetic_registry
        registry = synthetic_registry(config)
        store = AgencyStore(args.agency_db, registry.config, supervisor_agent=args.supervisor_agent or None)
        registry.context_handlers.update(default_registry(registry.config, store).context_handlers)
        task = store.submit(agent='manager', objective='Sahibinden operatörüne DEMO-101 ilanının ayrıntısını okuma görevi ver. Dönen fiyat ve alanı özetle ve tamamla. Başka araştırma yapma.',
            inputs={'synthetic': True, 'listing_id': 'DEMO-101'}, listing_ref='DEMO-101',
            request_key=args.request_key or 'agency-demo:' + uuid4().hex, mode='synthetic')
        engine = AgentEngine(store, registry)
        try:
            for _ in range(args.max_steps):
                if not engine.step(mode='synthetic'):
                    break
        finally:
            engine.close()
        result = store.overview()
        root = next(t for t in result['tasks'] if t['id'] == task)
        return {'task_id': task, 'state': root['state'], 'trace_id': root['trace_id'],
                'tasks': sum(t['trace_id'] == root['trace_id'] for t in result['tasks']), 'mode': 'synthetic',
                'provider': registry.agents['manager'].model.provider}
    engine = AgentEngine(store, default_registry(config, store))
    steps = 0
    try:
        while args.continuous or steps < args.max_steps:
            try:
                store.tick()
                from verda.agency.backup import maybe_backup
                maybe_backup(store)
            except sqlite3.Error:
                from verda.agency.health import worker_health
                engine.storage_error='SQLiteError'
                worker_health(store,engine.worker_id,'local','storage_error','SQLiteError')
                worked=False
            else:worked = engine.step(mode='local')
            steps += 1
            if not worked:
                if not args.continuous:
                    break
                time.sleep(5)
    finally:
        engine.close()
    return {'worker_iterations': steps, 'storage_error':engine.storage_error}


def region_daily(store, args, *, folder=Path('.local')):
    """One round of the olive channel. At 03:30 the Mac is locked and nobody can sign in, so what needed a login is done by the same process once the Mac
    is open. A road check that ran out of the day's TKGM questions goes on in it too, once they are free again. All of it ends well before the next
    night: launchd starts no second round beside a running one."""
    import fcntl
    from verda.agency import olive
    for resource in args.resume or []:
        was = olive.resume_channel(resource)
        print(f'{resource}: kanal durdurması kaldırıldı' + (f" (durmuştu: {was['reason']})" if was else ' (yoktu)'))
    lock = open(Path(folder) / f'regions.daily-{args.region}.lock', 'w')

    def take():                                                   # one round at a time: a nightly run never doubles a long one still going
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            print('Önceki zeytinlik turu hâlâ sürüyor; bu tur atlandı.')
            return False

    def round_(later):
        result = olive.daily(args.region, store, road_cap=olive.DAILY_ROAD if args.road is None else args.road, later=later)
        top = result.pop('top')
        print(json.dumps(result, ensure_ascii=False))
        for row in top:
            print(row, flush=True)
        return result

    until = time.time() + 18 * 3600
    if not take():
        return 0
    result = round_(args.rest)
    if args.no_wait:
        return 0
    if olive.waits_for_login(result):
        fcntl.flock(lock, fcntl.LOCK_UN)                          # given back while waiting: a round started by hand is not refused
        print('Giriş isteyen iş Mac açılınca yapılacak.', flush=True)
        if not olive.wait_until_open() or not take():
            return 0
        result = round_(True)
    at = None if args.road == 0 else olive.road_goes_on_at(result, until=until)
    if at:
        fcntl.flock(lock, fcntl.LOCK_UN)
        print(f"Yol kontrolü {time.strftime('%d.%m %H:%M', time.localtime(at))} sonrası sürecek.", flush=True)
        if olive.wait_for_questions(at, until=until) and take():
            result = olive.road_rest(args.region, store, road_cap=olive.DAILY_ROAD if args.road is None else args.road)
            result.pop('top')
            print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0


def says_login(store, resume=False, *, region='latmos', fetch=None, cache_dir=Path('.local'), now=None):
    """The owner's check that the sit map can be opened: signs in through e-Devlet (the login app is asked when the password is wanted) and reads the
    whole layer now, whatever the age of the copies. With `resume`, a stopped sit source is reopened (the owner's explicit choice)."""
    from verda.agency import olive, says
    if says.stopped_reason(store) and not resume:
        print(f'Sit kaynağı durdurulmuş ({says.stopped_reason(store)}); yeniden açmak için: verda agency-says-login --resume')
        return 1
    try:
        got = says.region_layer(region, cache_dir=cache_dir, now=now, fetch=fetch, login=True, renew=True, also=says.layer_path(store))
    except (says.ResourceBlocked, says.TransientToolError) as error:
        got = {'why': str(error)}
    if got['why']:
        print(f"Sit haritası yenilenemedi: {olive.sit_reason(got['why'])}")
        return 1
    print(f"Sit haritası e-Devlet oturumuyla okundu: {len(got['data']['features'])} alan; Datça kopyası {says.copy_day(store)} tarihli.")
    if resume:
        with store.transaction() as con:
            open_ = [r['id'] for r in con.execute("SELECT id FROM source_incidents WHERE resource='says' AND state='open'")]
        for incident in open_:
            store.resolve_source(incident, 'Owner reopened the sit map (agency-says-login --resume)')
        print(f'Durdurulmuş sit kaynağı yeniden açıldı ({len(open_)} kayıt).' if open_ else 'Açık bir durdurma kaydı yoktu.')
    return 0


def region_rank(args, *, enrich=None, sit=None, rank=None, out=print):
    """The olive channel's list: (optionally) new parcels and sit first, then the score of every live listing, best first."""
    from verda.agency import olive
    from verda.agency.registry import ResourceBlocked, TransientToolError
    notes = []
    if getattr(args, 'resume_climate', False):
        was = olive.resume_climate()
        notes.append('İklim kaynağı yeniden açıldı' + (f" (durmuştu: {was['reason']})" if was else ''))
    if args.refresh:
        result = (enrich or olive.enrich)(args.region)
        notes.append(f"Yeni parsel: {result['enriched']}" + (f", durdu: {result['stopped']}" if result['stopped'] else ''))
        try:
            from verda.agency import says
            notes.append(olive.sit_text((sit or says.region_check)(args.region)))
        except (ResourceBlocked, TransientToolError) as blocked:
            notes.append(f'Sit katmanına bakılamadı: {olive.sit_reason(blocked)}')
    rows, stopped = (rank or olive.rank)(args.region)
    rows = olive.dedupe_by_parcel(rows)
    if stopped:
        notes.append(f'İklim verisi durdu: {stopped} (kalanlar iklimsiz puanlandı)')
    if args.json:
        out(json.dumps([{'listing_id': r['listing_id'], **r['score'], 'climate': r.get('climate'),
                         **({'also': r['also']} if r.get('also') else {})} for r in rows[:args.top]], ensure_ascii=False, indent=1))
    else:
        for note in notes:
            out(note)
        for i, row in enumerate(rows[:args.top], 1):
            out(olive.line(i, row))
    return 0
