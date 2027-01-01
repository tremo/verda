from unittest.mock import Mock
import pytest
from verda.agency import parcel_bridge as bridge


POINT = bridge.BASE + '/parsel/37.0000000/28.0000000/'


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(bridge.RegionFetcher, 'platform_asked', None)
    monkeypatch.setattr(bridge.RegionFetcher, 'PLATFORM_GAP', 0)


def setup_bridge(monkeypatch, tmp_path, result, platform=None):
    cli = tmp_path / 'verda-parsel'
    cli.touch()
    monkeypatch.setenv('VERDA_PARCEL_CLI', str(cli))
    run = Mock(side_effect=lambda command, **_: Mock(returncode=0, stdout='ok') if command[1] == 'status' else result if command[1] == 'lookup'
               else platform or Mock(returncode=1, stderr='UCBP_LOGIN'))
    monkeypatch.setattr(bridge.subprocess, 'run', run)
    monkeypatch.setattr(bridge, 'BrowserTkgmFetcher', Mock())
    return bridge.RegionFetcher(), run


def test_native_lookup(monkeypatch, tmp_path):
    fetch, run = setup_bridge(monkeypatch, tmp_path, None, Mock(returncode=0, stdout='[{"id":1,"text":"Aydın"}]'))
    with pytest.raises(ValueError):
        fetch(bridge.BASE + '/parsel/../../secret')
    assert fetch(bridge.BASE + '/idariYapi/ilListe')[0]['id'] == 1
    assert [call.args[0][1:] for call in run.call_args_list] == [['list', 'idariyapi/illiste']]
    assert fetch.browser is None


@pytest.mark.parametrize('reason', ['HTTP_401', 'HTTP_403', 'HTTP_429', 'TKGM_BLOCKED'])
def test_no_retry_on_block(monkeypatch, tmp_path, reason):
    fetch, _ = setup_bridge(monkeypatch, tmp_path, Mock(returncode=1, stderr=reason))
    with pytest.raises(bridge.ResourceBlocked):
        fetch(POINT)
    assert fetch.browser is None


def test_old_extension(monkeypatch, tmp_path):
    fetch, _ = setup_bridge(monkeypatch, tmp_path, Mock(returncode=1, stderr='INVALID_REQUEST'))
    url = bridge.BASE + '/parsel/37.0000000/28.0000000/'
    fetch(url)
    fetch.browser.assert_called_once_with(url)
    fetch.close()
    fetch.browser.close.assert_called_once()


def test_invalid_data(monkeypatch, tmp_path):
    fetch, _ = setup_bridge(monkeypatch, tmp_path, Mock(returncode=0, stdout='{}'))
    with pytest.raises(bridge.TransientToolError, match='invalid_parcel_payload'):
        fetch(POINT)


def test_extension_block_skips_outlines_and_road_in_same_round(tmp_path):
    from verda.agency import olive
    from verda.agency.registry import AgencyConfig
    from verda.agency.store import AgencyStore
    store = AgencyStore(tmp_path / 'db', AgencyConfig(agents=(), tools=()), supervisor_agent=None)
    store.initialize()
    out = olive.daily('latmos', store, blocks=tmp_path / 'blocks.json', report=None,
                      scan=lambda: {}, emlakjet_=lambda: {}, hepsiemlak_=lambda: {}, enrich_=lambda: {'stopped': 'tkgm_extension_blocked_HTTP_403'},
                      outlines_=lambda: pytest.fail('unexpected outline request'),
                      road_=lambda _: pytest.fail('unexpected road request'),
                      sit=lambda: {'checked': 0}, read=lambda: {}, trees_=lambda: {},
                      nearby_=lambda: {}, rank_=lambda: ([], None))
    assert '403' in out['skipped']['tkgm']


def test_first_candidate_preserves_verdict_with_fewer_probes():
    from verda.agency import corridor
    subject = dict(parcel_key='2/3', neighborhood_id=4,
                   ring=[[28, 37], [28.001, 37], [28.001, 37.001], [28, 37]])
    def road(url):
        return {'properties': dict(adaNo='2', parselNo='4', mahalleId=4, nitelik='Yol')}
    full = corridor.analyse(subject, fetch=road, delay=0)
    short = corridor.analyse(subject, fetch=road, delay=0, first_candidate=True)
    assert full['verdict'] == short['verdict'] == 'corridor_candidate'
    assert short['requests'] < full['requests']
    assert short['corridor']['road_parcels'] == ['2/4']


def test_quota_reason_is_a_stop(monkeypatch, tmp_path):
    fetch, _ = setup_bridge(monkeypatch, tmp_path, Mock(returncode=1, stderr='HTTP_403_QUOTA'))
    with pytest.raises(bridge.ResourceBlocked, match='HTTP_403_QUOTA'):
        fetch(POINT)
    assert fetch.browser is None


def test_road_reports_interrupted_listing_without_saving_a_verdict(monkeypatch, tmp_path):
    import sqlite3
    from verda.agency import olive, corridor
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.execute('create table region_listings(region,listing_id,gone,land,first_seen,score)')
    db.execute('create table region_decisions(region,listing_id,decision)')
    land = '{"tkgm":"found","parcel_url":"/ara/idari/1/2/3","ring":[[28,37],[28,38],[29,37],[28,37]]}'
    db.execute('insert into region_listings(region,listing_id,gone,land,first_seen) values(?,?,?,?,?)', ('latmos', '42', 0, land, 1))
    def blocked(subject, ask, **options):
        assert isinstance(ask, olive.RoadQuestions) and ask.GAP >= 60 and ask.A_DAY < 120      # TKGM refused after 120 to 182 questions
        raise bridge.ResourceBlocked('tkgm_extension_blocked_HTTP_403')
    monkeypatch.setattr(corridor, 'frontage', blocked)
    result = olive.road('latmos', db=db)
    assert result['pending_listing_id'] == '42' and result['checked'] == 0
    assert db.execute('select land from region_listings').fetchone()[0] == land


RECORD = ('{"neighborhoodId":"42516","ada":"0","parcel":"941","area":"12.345,67","propertyType":"İKİ YÜZ AĞAÇLI ZEYTİNLİK","source":"ucbp",'
          '"geometry":{"type":"Polygon","coordinates":[[[28,37],[28.001,37],[28.001,37.001],[28,37]]]}}')


def actions(run):
    return [call.args[0][1] for call in run.call_args_list]


def test_the_platform_answers_a_numbered_parcel_and_tkgm_is_not_asked(monkeypatch, tmp_path):
    from verda.agency import olive
    from verda.agency.tkgm import validate_feature
    fetch, run = setup_bridge(monkeypatch, tmp_path, None, Mock(returncode=0, stdout=RECORD))
    feature = fetch(bridge.BASE + '/parsel/42516/0/941')
    assert run.call_args_list[0].args[0][1:] == ['query-ucbp', '42516', '0', '941'] and actions(run) == ['query-ucbp']
    found = validate_feature(feature, 'Deneme', 42516, '0', '941')
    assert found['official_area_m2'] == 12345.67 and olive.tree_count(found['property_type']) == 200
    with pytest.raises(ValueError):
        validate_feature(feature, 'Deneme', 42517, '0', '941')
    assert fetch.asked == {'ucbp': 1, 'tkgm': 0}


@pytest.mark.parametrize('kind,want', [('ZEYTİNLİK', 'Zeytinlik'), ('185 AĞAÇLI ZEYTİNLİK', '185 Ağaçlı Zeytinlik'), ('İNCİR BAHÇESİ VE BAĞ', 'İncir Bahçesi Ve Bağ'),
                                       ('KAYIP .ZEYTİNLİK .', 'Kayıp .Zeytinlik .'), ('ILICA (+TARLA)', 'Ilıca (+Tarla)'), (None, None)])
def test_kinds_are_written_as_tkgm_writes_them(kind, want):
    assert bridge.title(kind) == want


@pytest.mark.parametrize('reason', ['UCBP_LOGIN', 'UCBP_OFFLINE', 'UCBP_HTTP_403', 'UCBP_BLOCKED'])
def test_a_silent_platform_is_waited_for_and_tkgm_is_not_asked(monkeypatch, tmp_path, reason):
    """The owner, 30 Dec 2026: nothing goes to TKGM that the platform can answer, now or in the next round."""
    fetch, run = setup_bridge(monkeypatch, tmp_path, Mock(returncode=0, stdout='{"type":"Feature","properties":{"adaNo":"0"}}'), Mock(returncode=1, stderr=reason))
    for parcel in ('941', '942'):
        with pytest.raises(bridge.TransientToolError, match='ucbp_unavailable:' + reason) as silent:
            fetch(bridge.BASE + '/parsel/42516/0/' + parcel)
        assert silent.value.retry_after_seconds >= 60
    with pytest.raises(bridge.TransientToolError):
        fetch(bridge.BASE + '/idariYapi/ilListe')
    assert actions(run) == ['query-ucbp'] and fetch.asked['tkgm'] == 0
    assert fetch(POINT)['type'] == 'Feature' and fetch.asked['tkgm'] == 1             # a point has no other source


@pytest.mark.parametrize('reason', bridge.RegionFetcher.RECORD_GAPS)
def test_a_record_the_platform_does_not_hold_is_asked_at_tkgm(monkeypatch, tmp_path, reason):
    fetch, run = setup_bridge(monkeypatch, tmp_path, Mock(returncode=0, stdout='{"type":"Feature","properties":{"adaNo":"0"}}'), Mock(returncode=1, stderr=reason))
    assert fetch(bridge.BASE + '/parsel/42516/0/941')['type'] == 'Feature'
    assert actions(run) == ['query-ucbp', 'status', 'lookup']


@pytest.mark.parametrize('answers,waits,found', [(['UCBP_OFFLINE', None], [60], True), (['UCBP_OFFLINE'] * 4, [60, 120, 300], False), (['UCBP_HTTP_429'], [], False)])
def test_the_round_waits_out_a_silence_but_never_repeats_a_refused_question(monkeypatch, tmp_path, answers, waits, found):
    _, run = setup_bridge(monkeypatch, tmp_path, None)
    left, slept = list(answers), []
    def answer(command, **_):
        reason = left.pop(0)
        return Mock(returncode=1, stderr=reason) if reason else Mock(returncode=0, stdout=RECORD)
    run.side_effect = answer
    fetch = bridge.RegionFetcher(login=True, sleep=slept.append)
    if found:
        assert fetch(bridge.BASE + '/parsel/42516/0/941')['properties']['source'] == 'ucbp'
    else:
        with pytest.raises(bridge.TransientToolError, match='ucbp_unavailable'):
            fetch(bridge.BASE + '/parsel/42516/0/941')
    assert slept == waits and left == [] and fetch.asked['tkgm'] == 0


def test_questions_to_the_platform_keep_their_distance_across_fetchers(monkeypatch, tmp_path):
    _, run = setup_bridge(monkeypatch, tmp_path, None, Mock(returncode=0, stdout=RECORD))
    monkeypatch.setattr(bridge.RegionFetcher, 'PLATFORM_GAP', 20)
    clock, slept = [1000.0], []
    monkeypatch.setattr(bridge.time, 'monotonic', lambda: clock[0])
    def sleep(seconds):
        slept.append(seconds)
        clock[0] += seconds
    for pause in (0, 5, 60):
        clock[0] += pause
        bridge.RegionFetcher(sleep=sleep)(bridge.BASE + '/parsel/42516/0/941')
    assert slept == [15] and actions(run) == ['query-ucbp'] * 3


def test_a_missing_outline_waits_for_the_platform_and_the_road_check_goes_on(monkeypatch):
    import json, sqlite3
    from verda.agency import olive, corridor
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.execute('create table region_listings(region,listing_id,gone,land,first_seen,score)')
    db.execute('create table region_decisions(region,listing_id,decision)')
    ring = [[28, 37], [28, 38], [29, 37], [28, 37]]
    for listing, land in (('41', {}), ('42', {'ring': ring})):
        db.execute('insert into region_listings(region,listing_id,gone,land,first_seen) values(?,?,?,?,?)', ('latmos', listing, 0, json.dumps({'tkgm': 'found', 'parcel_url': '/ara/idari/1/2/3', **land}), int(listing)))
    def silent(land, fetch=None):
        raise bridge.TransientToolError('ucbp_unavailable:UCBP_OFFLINE')
    monkeypatch.setattr(corridor, 'frontage', lambda subject, ask, **_: {'verdict': 'inconclusive', 'requests': 1})
    assert olive.road('latmos', db=db, ring=silent) == {'checked': 1, 'stopped': None}


def test_a_parcel_the_platform_does_not_know_is_a_404_without_tkgm(monkeypatch, tmp_path):
    import urllib.error
    fetch, run = setup_bridge(monkeypatch, tmp_path, None, Mock(returncode=1, stderr='PARCEL_NOT_FOUND'))
    with pytest.raises(urllib.error.HTTPError) as error:
        fetch(bridge.BASE + '/parsel/42516/0/941')
    assert error.value.code == 404 and actions(run) == ['query-ucbp']


def test_a_stopped_tkgm_is_never_asked_and_points_never_go_to_the_platform(monkeypatch, tmp_path):
    _, run = setup_bridge(monkeypatch, tmp_path, None)
    fetch = bridge.RegionFetcher(tkgm=False)
    for path in ('/parsel/42516/0/941', '/parsel/37.0000000/28.0000000/'):
        with pytest.raises(bridge.ResourceBlocked, match='ucbp_unavailable'):
            fetch(bridge.BASE + path)
    assert actions(run) == ['query-ucbp']


def test_daily_reads_parcels_from_the_platform_while_tkgm_is_stopped(tmp_path):
    from verda.agency import olive
    from verda.agency.registry import AgencyConfig
    from verda.agency.store import AgencyStore
    store = AgencyStore(tmp_path / 'db', AgencyConfig(agents=(), tools=()), supervisor_agent=None)
    store.initialize()
    def run(enriched):
        blocks = tmp_path / 'blocks.json'
        olive.block_channel('tkgm', 'tkgm_extension_blocked_HTTP_403', path=blocks)
        before = blocks.read_text()
        out = olive.daily('latmos', store, blocks=blocks, report=None, scan=lambda: {}, emlakjet_=lambda: {}, hepsiemlak_=lambda: {}, enrich_=lambda: enriched, outlines_=lambda: {'fetched': 1, 'stopped': None},
                          road_=lambda _: pytest.fail('the road check needs TKGM'), sit=lambda: {'checked': 0}, read=lambda: {}, trees_=lambda: {},
                          nearby_=lambda: {}, rank_=lambda: ([], None))
        assert blocks.read_text() == before      # the platform's state neither clears nor adds a TKGM stop
        return out
    out = run({'enriched': 3, 'stopped': None})
    assert out['enrich']['enriched'] == 3 and out['outlines']['fetched'] == 1 and '403' in out['skipped']['tkgm']
    out = run({'enriched': 0, 'stopped': 'ucbp_unavailable:UCBP_HTTP_403'})
    assert 'outlines' not in out
    out['parcel_source'] = {'ucbp': 0, 'tkgm': 0, 'platform_down': 'UCBP_LOGIN'}
    assert 'ucbp.tucbs.gov.tr' in olive.report_text(out)


def test_a_reread_listing_keeps_what_was_found_about_the_same_parcel():
    from verda.agency.olive import keep_checks
    old = {'parcel_url': 'u', 'ring': [[28, 37]], 'road': {'verdict': 'corridor_candidate'}, 'says': {'at': 1}, 'said': {'road': 'x'}}
    assert keep_checks({'parcel_url': 'u', 'ring': [[28, 37]]}, old) == {'parcel_url': 'u', 'ring': [[28, 37]], 'road': old['road'], 'says': old['says']}
    assert 'road' in keep_checks({'parcel_url': 'u', 'ring': [[28.000005, 36.999996]]}, old)      # the same corner, once rounded to 5 decimals
    for new in ({'parcel_url': 'v', 'ring': [[28, 37]]}, {'parcel_url': 'u', 'ring': [[28, 37.00003]]}, {'parcel_url': 'u', 'ring': [[28, 37]], 'official_area_m2': 5}, {'parcel_url': 'u', 'ring': [[28, 38]]}, {'tkgm': 'not_found'}):
        assert keep_checks(dict(new), old) == new


def login_bridge(monkeypatch, tmp_path, app, **options):
    """app: what the login app answers (returncode, status). The platform is closed until the app says it is open."""
    _, run = setup_bridge(monkeypatch, tmp_path, None)
    (tmp_path / 'tkgm-ac').touch()
    state = {'open': False}
    def answer(command, **_):
        if command[0].endswith('tkgm-ac'):
            state['open'] = app[0] == 0
            return Mock(returncode=app[0], stderr=app[1])
        return Mock(returncode=0, stdout=RECORD) if state['open'] else Mock(returncode=1, stderr='UCBP_LOGIN')
    run.side_effect = answer
    return bridge.RegionFetcher(tkgm=False, **options), run


def test_a_closed_platform_is_opened_once_by_the_owners_app(monkeypatch, tmp_path):
    fetch, run = login_bridge(monkeypatch, tmp_path, (0, 'READY'), login=True)
    assert fetch(bridge.BASE + '/parsel/42516/0/941')['properties']['source'] == 'ucbp'
    assert actions(run) == ['query-ucbp', 'platform', 'query-ucbp'] and fetch.platform_down is None


def test_a_refused_login_is_not_repeated_and_says_why(monkeypatch, tmp_path):
    from verda.agency import olive
    fetch, run = login_bridge(monkeypatch, tmp_path, (1, 'mac_locked'), login=True)
    for _ in range(2):
        with pytest.raises(bridge.ResourceBlocked, match='UCBP_LOGIN'):
            fetch(bridge.BASE + '/parsel/42516/0/941')
        fetch.rest_until = 0
    assert actions(run).count('platform') == 1
    text = olive.report_text({'region': 'latmos', 'at': 0, 'parcel_source': {'ucbp': 0, 'platform_down': 'UCBP_LOGIN', 'platform_login': fetch.login_status}})
    assert 'Mac kilitli' in text and 'ucbp.tucbs.gov.tr' in text


def test_a_locked_mac_leaves_parcels_to_the_platform_and_points_to_tkgm(monkeypatch, tmp_path):
    fetch, run = login_bridge(monkeypatch, tmp_path, (1, 'mac_locked'), login=True)
    closed, fetch.tkgm = run.side_effect, True
    run.side_effect = lambda command, **k: Mock(returncode=0, stdout='{"type":"Feature","properties":{"adaNo":"0"}}') if command[1:2] in (['status'], ['lookup']) else closed(command, **k)
    with pytest.raises(bridge.TransientToolError, match='ucbp_unavailable:UCBP_LOGIN'):
        fetch(bridge.BASE + '/parsel/42516/0/941')
    assert fetch.asked['tkgm'] == 0 and 'lookup' not in actions(run)
    assert fetch(bridge.BASE + '/parsel/37.0000000/28.0000000/')['type'] == 'Feature' and fetch.asked['tkgm'] == 1
    fetch.login_status = 'daily_limit'                                    # nothing brings the platform back today: the parcel waits for tomorrow
    with pytest.raises(bridge.TransientToolError):
        fetch(bridge.BASE + '/parsel/42516/0/941')
    assert fetch.asked['tkgm'] == 1


def test_only_the_daily_round_may_ask_for_a_login(monkeypatch, tmp_path):
    fetch, run = login_bridge(monkeypatch, tmp_path, (0, 'READY'))
    with pytest.raises(bridge.ResourceBlocked):
        fetch(bridge.BASE + '/parsel/42516/0/941')
    assert actions(run) == ['query-ucbp']


def tkgm_bridge(monkeypatch, tmp_path, app, closed_for=1):
    """TKGM's session is closed for the first `closed_for` questions, or until the app opens it."""
    _, run = setup_bridge(monkeypatch, tmp_path, None)
    (tmp_path / 'tkgm-ac').touch()
    state = {'closed': closed_for}
    def answer(command, **_):
        if command[0].endswith('tkgm-ac'):
            state['closed'] -= 1
            return Mock(returncode=app[0], stderr=app[1])
        return Mock(returncode=1, stderr='AUTH_REQUIRED') if state['closed'] > 0 else Mock(returncode=0, stdout='{"type":"Feature","properties":{"adaNo":"0"}}')
    run.side_effect = answer
    return run, state


def test_a_closed_tkgm_session_is_reopened_by_the_owners_app_and_the_question_asked_again(monkeypatch, tmp_path):
    run, state = tkgm_bridge(monkeypatch, tmp_path, (0, 'READY'))
    fetch = bridge.RegionFetcher(login=True)
    assert fetch(POINT)['type'] == 'Feature'
    commands = [[call.args[0][0].rsplit('/', 1)[1], *call.args[0][1:2]] for call in run.call_args_list]
    assert commands == [['verda-parsel', 'status'], ['tkgm-ac'], ['verda-parsel', 'status'], ['verda-parsel', 'lookup']]      # no argument: TKGM
    state['closed'] = 1                                                                     # closes again at once: not reopened a second time
    with pytest.raises(bridge.ResourceBlocked, match='tkgm_login_required'):
        fetch(POINT)
    fetch.tkgm_opened -= fetch.TKGM_SESSION                                                 # an hour later it is
    assert fetch(POINT)['type'] == 'Feature'


def test_a_login_the_app_refused_is_not_asked_for_again_in_the_same_run(monkeypatch, tmp_path):
    run, _ = tkgm_bridge(monkeypatch, tmp_path, (1, 'mac_locked'), closed_for=9)
    fetch = bridge.RegionFetcher(login=True)
    for _ in range(2):
        with pytest.raises(bridge.ResourceBlocked, match='tkgm_login_required'):
            fetch(POINT)
    assert fetch.tkgm_login == 'mac_locked' and sum(call.args[0][0].endswith('tkgm-ac') for call in run.call_args_list) == 1
    run.reset_mock()
    with pytest.raises(bridge.ResourceBlocked):                                             # and without permission nobody is asked
        bridge.RegionFetcher()(POINT)
    assert not any(call.args[0][0].endswith('tkgm-ac') for call in run.call_args_list)


@pytest.mark.parametrize('code,said,want', [(0, 'x\nREADY', 'READY'), (1, 'daily_limit', 'daily_limit'), (1, '', 'NO_RESULT'), (0, 'something', 'NO_RESULT')])
def test_every_site_is_opened_through_one_door(monkeypatch, tmp_path, code, said, want):
    cli = tmp_path / 'verda-parsel'
    assert bridge.open_site('says', cli=cli) == 'NO_LOGIN_APP'
    (tmp_path / 'tkgm-ac').touch()
    run = Mock(return_value=Mock(returncode=code, stderr=said))
    monkeypatch.setattr(bridge.subprocess, 'run', run)
    assert bridge.open_site('says', cli=cli) == want and run.call_args.args[0][1:] == ['says']


# ---- the road check with fewer questions, on a small made-up cadastre: 28 m wide parcels side by side, a road under them ---------------------

def cadastre(road=True):
    """Parcel 101/5 between two neighbours; under it a 10 m strip without a number (the road) and 102/1 across it, or 101/9 touching it."""
    step, x0, y0 = 0.0004, 28.0, 37.0
    box = lambda x, y, w, h: [[x, y], [x + w, y], [x + w, y + h], [x, y + h], [x, y]]
    below = box(x0 - step, y0 - 0.0011, 3 * step, 0.001) if road else box(x0 - step, y0 - 0.001, 3 * step, 0.001)
    parcels = {('101', '4'): box(x0 - step, y0, step, step), ('101', '5'): box(x0, y0, step, step), ('101', '6'): box(x0 + step, y0, step, step),
               ('101', '7'): box(x0 - step, y0 + step, 3 * step, step), ('102', '1'): below}
    def answer(url):
        import urllib.error
        lat, lon = map(float, url.rstrip('/').split('/')[-2:])
        for (ada, parsel), ring in parcels.items():
            (left, bottom), (right, top) = ring[0], ring[2]
            if left <= lon <= right and bottom <= lat <= top:
                return {'type': 'Feature', 'geometry': {'type': 'Polygon', 'coordinates': [ring]},
                        'properties': {'adaNo': ada, 'parselNo': parsel, 'mahalleId': 4, 'nitelik': 'Zeytinlik'}}
        raise urllib.error.HTTPError(url, 404, 'Not Found', None, None)
    return {'parcel_key': '101/5', 'neighborhood_id': 4, 'ring': parcels['101', '5']}, answer


@pytest.mark.parametrize('road,verdict', [(True, 'corridor_candidate'), (False, 'all_edges_numbered_neighbors')])
def test_a_known_neighbour_is_not_asked_about_again_and_the_verdict_stays(road, verdict):
    from verda.agency import corridor
    subject, answer = cadastre(road)
    asked = []
    count = lambda url: asked.append(url) or answer(url)
    full = corridor.analyse(subject, fetch=count, sleep=lambda s: None)
    many, asked[:] = len(asked), []
    short = corridor.frontage(subject, count)
    assert full['verdict'] == short['verdict'] == verdict and short['requests'] == len(asked) < many
    if not road:
        assert len(asked) == 4                                                              # four neighbours, four questions


def test_a_parcel_with_too_many_neighbours_stays_unknown_instead_of_running_on():
    from verda.agency import corridor
    subject, answer = cadastre(road=False)
    found = corridor.frontage(subject, answer, cap=2)
    assert found['verdict'] == 'inconclusive' and found['requests'] == 2


def test_a_big_neighbour_with_holes_is_asked_about_once():
    # Dec 2026: a forest parcel with holes was not trusted as a known neighbour, and one parcel cost 54 questions for its three neighbours
    from verda.agency import corridor
    subject, answer = cadastre(road=False)
    left, bottom = subject['ring'][0]
    hole = [[left - 0.0009, bottom + 0.0006], [left - 0.0008, bottom + 0.0006], [left - 0.0008, bottom + 0.0007], [left - 0.0009, bottom + 0.0006]]
    shell = [[left - 0.001, bottom - 0.001], [left + 0.0014, bottom - 0.001], [left + 0.0014, bottom + 0.0014], [left - 0.001, bottom + 0.0014], [left - 0.001, bottom - 0.001]]
    forest = {'type': 'Feature', 'geometry': {'type': 'Polygon', 'coordinates': [shell, subject['ring'], hole]},
              'properties': {'adaNo': '101', 'parselNo': '1', 'mahalleId': 4, 'nitelik': 'Orman'}}
    found = corridor.frontage(subject, lambda url: forest)
    assert (found['verdict'], found['requests']) == ('all_edges_numbered_neighbors', 1)
    several = {**forest, 'geometry': {'type': 'MultiPolygon', 'coordinates': [[hole], [shell, subject['ring']]]}}
    assert corridor.frontage(subject, lambda url: several)['requests'] == 1
    assert not corridor._covers(forest, *[sum(p[i] for p in subject['ring'][:4]) / 4 for i in (0, 1)])      # the hole itself is not the forest


def test_a_road_with_its_own_number_and_open_land_around():
    import urllib.error
    from verda.agency import corridor
    subject, answer = cadastre(road=False)
    def road(url):
        found = answer(url)
        return {**found, 'properties': {**found['properties'], 'nitelik': 'Yol'}} if found['properties']['parselNo'] == '1' else found
    found = corridor.frontage(subject, road)
    assert found['verdict'] == 'corridor_candidate' and found['corridor']['road_parcels'] == ['102/1'] and found['corridor']['edges'] == [0]
    def nothing(url):
        raise urllib.error.HTTPError(url, 404, 'Not Found', None, None)
    open_land = corridor.frontage(subject, nothing)                                          # an empty answer is never a road by itself
    assert open_land['verdict'] == 'inconclusive' and open_land['requests'] <= corridor.PARCEL_CAP and open_land['corridor'] is None


def test_the_road_check_stops_on_a_refusal_and_on_a_source_that_keeps_failing():
    import urllib.error
    from verda.agency import corridor
    subject, _ = cadastre()
    def says(code):
        def fetch(url):
            raise urllib.error.HTTPError(url, code, 'x', None, None)
        return fetch
    with pytest.raises(bridge.ResourceBlocked, match='tkgm_http_403'):
        corridor.frontage(subject, says(403))
    found = corridor.frontage(subject, says(500))
    assert (found['verdict'], found['stopped'], found['requests']) == ('inconclusive', 'repeated_failures', 3)
