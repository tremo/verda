"""The official sit check: outline against the ministry's layer, then a fact, then the decision. All data is synthetic."""
import json

from test_facts import ID, client, fake_net, listing_payload, parcel_feature, python_listing_store, read, status, table
from verda.agency import says
from verda.facts.extract import extract

PARCEL = [[27.5, 36.7], [27.6, 36.7], [27.6, 36.8], [27.5, 36.8], [27.5, 36.7]]


def area(status_text, x0=27.45, x1=27.65, y0=36.65, y1=36.85):
    return {'type': 'Feature', 'properties': {'SitDurum': status_text, 'KararNo': '7377', 'KararTarih': '21.07.2011', 'Kisitlar': '728 nolu İlke Kararı'},
            'geometry': {'type': 'Polygon', 'coordinates': [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}}


def layer_of(*features):
    return {'features': list(features)}


def test_the_share_of_the_parcel_inside_each_degree_decides_the_class():
    assert says.classify(says.overlap(PARCEL, layer_of())['fractions']) == 'none'
    assert says.classify(says.overlap(PARCEL, layer_of(area('2.Derece Doğal Sit Alanı')))['fractions']) == 'second'
    # the whole parcel in a second-degree area and a corner in a first-degree one: the stricter degree counts once it is more than a sliver
    corner = area('1.Derece Doğal Sit Alanı', 27.45, 27.53, 36.65, 36.85)
    assert says.classify(says.overlap(PARCEL, layer_of(area('2.Derece Doğal Sit Alanı'), corner))['fractions']) == 'first'
    sliver = area('2.Derece Doğal Sit Alanı', 27.45, 27.505, 36.65, 36.85)
    assert says.classify(says.overlap(PARCEL, layer_of(sliver))['fractions']) == 'boundary'          # 5 % of the width: not a sit
    # the 2012 regulation's zones are their own class (shown in red, researched); a degree still wins; other names make nothing
    for zone in ('Kesin Korunacak Hassas Alan', 'Nitelikli Doğal Koruma Alanı', 'SÜRDÜRÜLEBİLİR KORUMA VE KONTROLLÜ KULLANIM ALANI'):
        assert says.classify(says.overlap(PARCEL, layer_of(area(zone)))['fractions']) == 'zone'
    assert says.classify(says.overlap(PARCEL, layer_of(area('Nitelikli Doğal Koruma Alanı'), area('2.Derece Doğal Sit Alanı')))['fractions']) == 'second'
    assert says.classify(says.overlap(PARCEL, layer_of(area('Özel Çevre Koruma Bölgesi')))['fractions']) == 'none'


def test_only_a_clear_answer_becomes_a_natural_sit_fact():
    got = lambda c: extract('sit.says', 'o1', 'local', {'listing_id': ID, 'classification': c, 'layer': 'tabiatvarlik:VatandasSitAlani'}, ID)
    assert [(p.field, p.value, p.proposer) for p in got('second')] == [('natural_sit', 'second_degree', 'code:says_overlay@1')]
    assert got('none')[0].value == 'none' and got('first')[0].value == 'first_degree'
    assert got('boundary') == [] and got('no_geometry') == []


def official_store(tmp_path, features):
    box = {}
    store, registry = python_listing_store(tmp_path, [listing_payload()], extra={
        'tkgm.lookup': client(tmp_path / 'x', fetch=fake_net(parcel_feature())).lookup,
        'sit.says': lambda a: says.check(box['store'], a, now=5.0, fetch=lambda url: json.dumps(layer_of(*features)).encode())})
    box['store'] = store
    read(store, registry, 'listing')
    read(store, registry, 'tkgm', tool='tkgm.lookup', agent='parcel', start=10, inputs={'parcel_key': '123/45', 'neighborhood': 'Kızlan'})
    read(store, registry, 'sit', tool='sit.says', agent='parcel', start=20)
    return store


def test_a_first_degree_sit_on_the_official_map_eliminates_before_anyone_is_asked(tmp_path):
    store = official_store(tmp_path, [area('1.Derece Doğal Sit Alanı')])
    view = status(store)
    assert view['facts']['natural_sit'] == {**view['facts']['natural_sit'], 'value': 'first_degree', 'grade': 'resmi', 'source_kind': 'official'}
    assert view['decision']['state'] == 'excluded' and 'first_degree_natural_sit' in view['decision']['reasons']
    assert view['seen']['says_checked'] is True


def test_an_official_no_sit_overrides_nothing_but_a_seller_who_says_otherwise_stays_visible(tmp_path):
    store = official_store(tmp_path, [])
    view = status(store)
    assert view['facts']['natural_sit']['value'] == 'none' and view['facts']['natural_sit']['grade'] == 'resmi'
    assert 'natural_sit' not in view['decision']['reasons']          # the archaeological question is still open, the natural one is settled
    assert table(store, "SELECT tool FROM observations WHERE tool='sit.says'")


def test_the_official_sit_check_is_queued_before_any_question_goes_out(tmp_path):
    from verda.agency.queue import work_queue
    box = {}
    store, registry = python_listing_store(tmp_path, [listing_payload()], extra={
        'tkgm.lookup': client(tmp_path / 'x', fetch=fake_net(parcel_feature())).lookup,
        'sit.says': lambda a: says.check(box['store'], a, now=5.0, fetch=lambda url: json.dumps(layer_of()).encode())})
    box['store'] = store
    read(store, registry, 'listing')
    read(store, registry, 'tkgm', tool='tkgm.lookup', agent='parcel', start=10, inputs={'parcel_key': '123/45', 'neighborhood': 'Kızlan'})
    before = work_queue(store, {}, mode='local')
    assert [g['action'] for g in before['groups'] if g['action'] == 'sit.says'] == ['sit.says']
    assert ID in before['skipped_ids'].get('waits_for_says', []) or not any(g['action'] == 'sahibinden.send_message' for g in before['groups'])
    read(store, registry, 'sit', tool='sit.says', agent='parcel', start=20)
    after = work_queue(store, {}, mode='local')
    assert not any(g['action'] == 'sit.says' for g in after['groups'])


def test_every_deed_of_a_sale_is_overlaid_and_a_changed_parcel_is_checked_again(tmp_path):
    """A second deed (ring to the east) lies in a first-degree area: the sale is first degree although the main parcel is clear.
    After the parcels change, the old overlay no longer covers the sale."""
    east = [[27.7, 36.7], [27.8, 36.7], [27.8, 36.8], [27.7, 36.8], [27.7, 36.7]]
    box = {}
    store, registry = python_listing_store(tmp_path, [listing_payload()], extra={
        'tkgm.lookup': lambda a: client(tmp_path / ('x' + a['parcel_key'].replace('/', '_')),
                                        fetch=fake_net(parcel_feature(parsel=a['parcel_key'].split('/')[1], ring=east if a['parcel_key'] == '123/46' else None))).lookup(a),
        'sit.says': lambda a: says.check(box['store'], a, now=5.0, fetch=lambda url: json.dumps(layer_of(area('1.Derece Doğal Sit Alanı', 27.65, 27.85, 36.65, 36.85))).encode())})
    box['store'] = store
    read(store, registry, 'listing')
    read(store, registry, 'tkgm', tool='tkgm.lookup', agent='parcel', start=10, inputs={'parcel_key': '123/45', 'neighborhood': 'Kızlan'})
    assert says.stale(store, ID, 'local', ['123/45']) is True                     # never checked
    read(store, registry, 'sit', tool='sit.says', agent='parcel', start=20)
    assert status(store)['facts']['natural_sit']['value'] == 'none' and says.stale(store, ID, 'local', ['123/45']) is False
    with store.transaction() as con:
        store.facts.decide(con, ID, 'local', 'sale_parcels', ['123/45', '123/46'], 'ikinci tapu', 30.0)
    view = status(store)
    assert view['parcels'] == ['123/45', '123/46'] and view['next_action'] == {'action': 'tkgm.lookup', 'why': 'sale_parcel_unchecked', 'parcel': '123/46', 'part': True}
    read(store, registry, 'tkgm2', tool='tkgm.lookup', agent='parcel', start=40, inputs={'parcel_key': '123/46', 'neighborhood': 'Kızlan', 'part': True})
    assert says.stale(store, ID, 'local', ['123/45', '123/46']) is True          # the sale grew: the earlier overlay does not cover it
    read(store, registry, 'sit2', tool='sit.says', agent='parcel', start=50)
    view = status(store)
    assert view['decision']['state'] == 'excluded' and 'first_degree_natural_sit' in view['decision']['reasons']
    total = view['facts']['sale_area_m2']
    assert total['value'] == 3020.8 and total['source_ref'] == '123/45 + 123/46' and len(total['parts']) == 2      # 1510.40 per deed in the fake


# ---- the ministry's server closed to us (it asks for a login since about 23 Oct 2026): the saved copy answers, with its date --------
SAVED_AT = 1792756800.0            # 23 Oct 2026, 12:00 local time


def closed_source_store(tmp_path, features, calls):
    import os

    def net(url):
        calls.append(url)
        raise AssertionError('a stopped source is never contacted')
    box = {}
    store, registry = python_listing_store(tmp_path, [listing_payload()], extra={
        'tkgm.lookup': client(tmp_path / 'x', fetch=fake_net(parcel_feature())).lookup,
        'sit.says': lambda a: says.check(box['store'], a, now=SAVED_AT + 17 * 86400, fetch=net)})
    box['store'] = store
    read(store, registry, 'listing')
    read(store, registry, 'tkgm', tool='tkgm.lookup', agent='parcel', start=10, inputs={'parcel_key': '123/45', 'neighborhood': 'Kızlan'})
    if features is not None:
        says.layer_path(store).write_text(json.dumps(layer_of(*features)))
        os.utime(says.layer_path(store), (SAVED_AT, SAVED_AT))
    with store.transaction() as con:
        con.execute("INSERT OR IGNORE INTO resources(key) VALUES('says')")
        con.execute("INSERT OR REPLACE INTO resources(key, halted) VALUES('says', 'says_http_401')")
        con.execute("INSERT INTO source_incidents(id,resource,mode,reason,state,created_at) VALUES('inc-says','says','local','says_http_401','open',100.0)")
    return store, registry


def test_while_the_source_is_closed_the_saved_copy_answers_and_the_fact_carries_the_copys_date(tmp_path):
    from verda.agency.queue import work_queue
    calls = []
    store, registry = closed_source_store(tmp_path, [area('2.Derece Doğal Sit Alanı')], calls)
    assert [g['action'] for g in work_queue(store, {}, mode='local')['groups'] if g['action'] == 'sit.says'] == ['sit.says']      # handed out although the source is stopped
    read(store, registry, 'sit', tool='sit.says', agent='parcel', start=20)
    assert calls == []
    fact = status(store)['facts']['natural_sit']
    assert fact['value'] == 'second_degree' and fact['grade'] == 'resmi' and fact['source_ref'].endswith('@2026-10-23')
    payload = json.loads(table(store, "SELECT payload FROM observations WHERE tool='sit.says'")[0]['payload'])
    assert payload['layer_origin'] == 'saved_copy' and payload['layer_as_of'] == SAVED_AT and payload['feature_count'] == 1
    # answering from the copy never reopens the source: that stays a person's decision
    assert table(store, "SELECT halted, owner FROM resources WHERE key='says'") == [{'halted': 'says_http_401', 'owner': None}]
    assert table(store, "SELECT state FROM source_incidents WHERE id='inc-says'") == [{'state': 'open'}]
    assert table(store, "SELECT state FROM tool_calls WHERE tool='sit.says'") == [{'state': 'complete'}]


def test_without_a_saved_copy_a_closed_source_keeps_the_check_waiting(tmp_path):
    import pytest
    from verda.agency.queue import work_queue
    from verda.agency.registry import ResourceBlocked
    store, registry = closed_source_store(tmp_path, None, [])
    assert not any(g['action'] == 'sit.says' for g in work_queue(store, {}, mode='local')['groups'])
    with pytest.raises(ResourceBlocked, match='says_http_401'):
        says.check(store, {'listing_id': ID}, fetch=lambda url: 1 / 0)
    says.layer_path(store).write_text('not json')                       # an unreadable file is no copy
    assert says.saved_layer(says.layer_path(store)) is None and says.copy_day(store) is None


def test_a_live_answer_names_no_copy_date_and_a_fresh_download_is_the_layers_own_day():
    live = {'classification': 'none', 'layer': says.LAYER, 'layer_origin': 'live', 'layer_as_of': SAVED_AT}
    saved = {**live, 'layer_origin': 'saved_copy'}
    ref = lambda payload: extract('sit.says', 'o1', 'local', {'listing_id': ID, **payload}, ID)[0].source_ref
    assert ref(live) == 'says:' + says.LAYER and ref(saved) == 'says:' + says.LAYER + '@2026-10-23'
    assert ref({'classification': 'none', 'layer': says.LAYER}) == 'says:' + says.LAYER                 # records from before the date was written


def test_a_closed_sit_source_with_a_copy_is_information_not_an_alarm(tmp_path):
    from verda.agency.attention import attention
    store, _ = closed_source_store(tmp_path, [area('2.Derece Doğal Sit Alanı', x0=10.0, x1=11.0)], [])       # a copy with areas elsewhere
    item = next(i for i in attention(store, now=SAVED_AT + 17 * 86400, queue={'skipped_ids': {}})['items'] if i['key'] == 'incident:inc-says')
    assert item['kind'] == 'source_on_saved_copy' and item['severity'] == 'info' and '23.10.2026' in item['detail'] and 'aşmaya çalışmaz' in item['detail']
    from verda.publish import status as page
    health = page.build(store, now=SAVED_AT + 17 * 86400, running={})['health']
    line = next(h for h in health if 'sit haritası' in h['text'])
    assert line['level'] == 'warn' and '23.10.2026' in line['text'] and not any(h['text'].startswith('Kaynak engelli: says') for h in health)
    says.layer_path(store).unlink()                                       # no copy: the stop is the user's concern again
    item = next(i for i in attention(store, now=SAVED_AT + 17 * 86400, queue={'skipped_ids': {}})['items'] if i['key'] == 'incident:inc-says')
    assert item['kind'] == 'source_blocked' and item['severity'] == 'action'


# ---- signing in to the ministry's map with the owner's CSB account (synthetic login service; no network) ----------------------------

import io
import urllib.error

import pytest

FORM = ('<html><form id="kc-form-login" action="https://giris.csb.gov.tr/auth/realms/CSB/login-actions/authenticate?session_code=a&amp;tab_id=b" '
        'method="post"><input name="username"><input name="password" type="password"><input name="credentialId"></form></html>')


def _jwt(exp):
    import base64
    part = base64.urlsafe_b64encode(json.dumps({'exp': exp}).encode()).decode().rstrip('=')
    return f'h.{part}.s'


APP_KEY = _jwt(5000)


class FakeLogin:
    """Stands in for urllib's opener: the form page, then the answer to the posted form."""
    def __init__(self, answer, form=FORM, exchange=None):
        self.answer, self.form, self.posted = answer, form, []
        self.exchange = exchange if exchange is not None else {'hasError': False, 'data': APP_KEY}

    def open(self, request, timeout=None):
        if request.data is None:
            return io.BytesIO(self.form.encode())
        if request.full_url == says.EXCHANGE_URL:
            self.exchanged = json.loads(request.data)
            return io.BytesIO(json.dumps(self.exchange).encode())
        self.posted.append((request.full_url, dict(urllib.parse.parse_qsl(request.data.decode()))))
        if isinstance(self.answer, str) and self.answer.startswith('https://'):
            raise urllib.error.HTTPError(request.full_url, 302, 'Found', {'Location': self.answer}, None)
        return io.BytesIO(self.answer.encode())


def env(tmp_path, text='SAYS_USERNAME=owner@example.com\nSAYS_PASSWORD="s3cret"\n'):
    path = tmp_path / 'says.env'
    path.write_text(text)
    return path


def test_the_owners_account_signs_in_and_only_the_login_form_receives_it(tmp_path):
    fake = FakeLogin('https://says.csb.gov.tr/#state=x&access_token=TOKEN1&token_type=bearer&expires_in=300')
    got = says.login(env(tmp_path), now=1000.0, opener=fake)
    assert fake.exchanged == {'token': 'TOKEN1'}                                   # the login is traded for SAYS's own key
    assert got == {'access_token': APP_KEY, 'expires_at': 5000 - 60}
    url, form = fake.posted[0]
    assert urllib.parse.urlparse(url).hostname == 'giris.csb.gov.tr'
    assert form['username'] == 'owner@example.com' and form['password'] == 's3cret'


def test_a_login_that_is_not_the_plain_form_stops_for_the_owner(tmp_path):
    with pytest.raises(says.LoginStopped, match='says_login_not_configured'):
        says.login(tmp_path / 'missing.env', opener=FakeLogin('x'))
    with pytest.raises(says.LoginStopped, match='says_login_rejected'):          # the form came back: wrong password
        says.login(env(tmp_path), opener=FakeLogin('<form id="kc-form-login" action="https://giris.csb.gov.tr/x">Invalid username or password</form>'))
    with pytest.raises(says.LoginStopped, match='says_login_needs_person'):      # a one-time code asked after the password
        says.login(env(tmp_path), opener=FakeLogin('<form action="https://giris.csb.gov.tr/x"><input name="otp"></form>'))
    with pytest.raises(says.LoginStopped, match='says_login_form_changed'):      # a captcha on the form itself, or a form posting elsewhere
        says.login(env(tmp_path), opener=FakeLogin('x', form=FORM.replace('</form>', '<div class="g-recaptcha"></div></form>')))
    with pytest.raises(says.LoginStopped, match='says_login_form_changed'):
        says.login(env(tmp_path), opener=FakeLogin('x', form=FORM.replace('giris.csb.gov.tr', 'evil.example')))


def test_the_session_is_kept_privately_until_it_runs_out(tmp_path):
    calls = []
    def sign_in(env_file, now):
        calls.append(now)
        return {'access_token': f'T{len(calls)}', 'expires_at': now + 100}
    token_file = tmp_path / 'session.json'
    assert says.session(env(tmp_path), token_file, now=0, sign_in=sign_in)['access_token'] == 'T1'
    assert says.session(env(tmp_path), token_file, now=50, sign_in=sign_in)['access_token'] == 'T1'     # still valid: no new login
    assert says.session(env(tmp_path), token_file, now=150, sign_in=sign_in)['access_token'] == 'T2'    # ran out: signs in again
    assert oct(token_file.stat().st_mode & 0o777) == '0o600'
    assert says.session(tmp_path / 'none.env', tmp_path / 'other.json', now=0, sign_in=sign_in) is None


def test_a_refused_session_is_renewed_once_then_the_source_stops(tmp_path):
    sessions, tokens = iter([{'access_token': 'OLD'}, {'access_token': 'NEW'}]), []
    def current(env_file, token_file, fresh=False):
        return next(sessions)
    def get(url, timeout, token):
        tokens.append(token)
        if token == 'OLD':
            raise urllib.error.HTTPError(url, 401, 'Unauthorized', {}, None)
        return b'{"features": []}'
    assert says._get('u', get=get, current=current) == b'{"features": []}' and tokens == ['OLD', 'NEW']
    def always_401(url, timeout, token):
        raise urllib.error.HTTPError(url, 401, 'Unauthorized', {}, None)
    with pytest.raises(says.ResourceBlocked, match='says_http_401'):
        says._get('u', get=always_401, current=lambda *a, **k: {'access_token': 'X'})
    with pytest.raises(says.ResourceBlocked, match='says_login_not_configured'):
        says._get('u', get=always_401, current=lambda *a, **k: None)
    def slow_down(url, timeout, token):
        raise urllib.error.HTTPError(url, 429, 'Too Many Requests', {}, None)
    with pytest.raises(says.ResourceBlocked, match='says_http_429'):              # a 429 is never retried
        says._get('u', get=slow_down, current=lambda *a, **k: {'access_token': 'X'})


def test_a_region_is_checked_on_the_parcel_centre_and_kept_in_its_own_store(tmp_path):
    import sqlite3
    from verda.agency import regions
    db = regions.region_db(tmp_path / 'regions.sqlite')
    for lid, centre in (('111', [36.75, 27.55]), ('222', [37.5, 28.0])):
        db.execute('INSERT INTO region_listings(region, listing_id, land) VALUES(?,?,?)', ('latmos', lid, json.dumps({'centre': centre})))
    db.commit()
    layer = layer_of(area('1.Derece Doğal Sit Alanı'))
    got = says.region_check('latmos', db=db, cache_dir=tmp_path, now=10.0, fetch=lambda url: json.dumps(layer).encode())
    assert got['checked'] == 2 and got['in_area'] == [('111', ['1.Derece Doğal Sit Alanı'])]
    land = json.loads(db.execute("SELECT land FROM region_listings WHERE listing_id='222'").fetchone()['land'])
    assert land['says'] == {'checked_at': 10.0, 'method': 'parcel_centre', 'areas': []}


def test_the_owners_login_check_reports_without_showing_the_secret_and_reopens_only_when_asked(tmp_path, monkeypatch, capsys):
    from verda.agency import commands
    from test_facts import python_listing_store as make
    store, _ = make(tmp_path, [listing_payload()])
    monkeypatch.setattr(says, 'ENV_FILE', env(tmp_path))
    monkeypatch.setattr(says, 'TOKEN_FILE', tmp_path / 'session.json')
    with store.transaction() as con:
        con.execute("INSERT INTO source_incidents(id,resource,mode,reason,state,created_at) VALUES('i1','says','local','says_http_401','open',1)")
        con.execute("INSERT OR REPLACE INTO resources(key, halted) VALUES('says', 'says_http_401')")
    login = lambda env_file, now: {'access_token': 'SECRET-TOKEN', 'expires_at': 9e12}
    layer = json.dumps(layer_of(area('2.Derece Doğal Sit Alanı'))).encode()
    assert commands.says_login(store, login=login, fetch=lambda url: layer) == 0
    assert stopped(store) == 'says_http_401'                                       # without --resume nothing is reopened
    assert commands.says_login(store, resume=True, login=login, fetch=lambda url: layer) == 0
    assert stopped(store) is None
    out = capsys.readouterr().out
    assert '1 alan okundu' in out and 'SECRET' not in out and 's3cret' not in out


def stopped(store):
    with store.transaction() as con:
        row = con.execute("SELECT halted FROM resources WHERE key='says'").fetchone()
    return row['halted'] if row else None


def test_a_regulation_zone_is_a_red_condition_never_an_elimination_or_a_cut():
    from verda.policy import Policy, ScreeningFacts, evaluate
    got = extract('sit.says', 'o1', 'local', {'listing_id': ID, 'classification': 'zone', 'layer': 'tabiatvarlik:VatandasSitAlani'}, ID)
    assert [(p.field, p.value) for p in got] == [('natural_sit', 'protected_zone')]
    decision = evaluate(ScreeningFacts(natural_sit='protected_zone', evidence_refs={'natural_sit': ['o1']}), Policy())
    assert decision.state != 'excluded' and 'natural_sit_protected_zone' in decision.conditions
    assert 'natural_sit_protected_zone' not in decision.penalties


def test_telegram_writes_the_zone_in_red():
    from verda.agency import telegram
    from verda.agency.chat import _row
    row = lambda conditions: _row({'listing_id': '1000000101', 'conditions': conditions})
    assert '🔴' in telegram.card(row(['natural_sit_protected_zone']))
    assert '🔴' not in telegram.card(row(['natural_sit_second_degree']))


def test_a_refused_exchange_stops_for_the_owner(tmp_path):
    good = 'https://says.csb.gov.tr/#access_token=T&expires_in=300'
    with pytest.raises(says.LoginStopped, match='says_exchange_refused'):
        says.login(env(tmp_path), opener=FakeLogin(good, exchange={'hasError': True, 'message': 'x', 'data': None}))


def test_a_region_that_grew_is_not_checked_against_the_copy_of_its_old_box(tmp_path, monkeypatch):
    from verda.agency import regions
    db = regions.region_db(tmp_path / 'regions.sqlite')
    asked = []
    fetch = lambda url: asked.append(url) or json.dumps(layer_of(area('1.Derece Doğal Sit Alanı'))).encode()
    says.region_check('latmos', db=db, cache_dir=tmp_path, now=10.0, fetch=fetch)
    says.region_check('latmos', db=db, cache_dir=tmp_path, now=11.0, fetch=fetch)
    assert len(asked) == 1                                                        # the same box: the day's copy
    monkeypatch.setitem(regions.REGIONS['latmos'], 'bbox', '27.0,37.0,29.0,38.0')
    says.region_check('latmos', db=db, cache_dir=tmp_path, now=12.0, fetch=fetch)
    assert len(asked) == 2 and '29.0' in asked[-1]


def test_a_region_parcel_with_an_outline_is_checked_whole_and_a_sliver_is_only_a_boundary(tmp_path):
    from verda.agency import regions
    db = regions.region_db(tmp_path / 'regions.sqlite')
    layer = layer_of(area('1.Derece Doğal Sit Alanı'))
    poly = layer['features'][0]['geometry']['coordinates'][0]
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    x1, y0, y1 = max(xs), min(ys), max(ys)
    w = (y1 - y0)
    sliver = [[x1 - w * 0.03, y0], [x1 + w, y0], [x1 + w, y1], [x1 - w * 0.03, y1], [x1 - w * 0.03, y0]]   # ~3 % inside
    inside = [[x1 - w * 0.6, y0], [x1 + w * 0.4, y0], [x1 + w * 0.4, y1], [x1 - w * 0.6, y1], [x1 - w * 0.6, y0]]  # ~60 % inside
    for lid, ring in (('111', sliver), ('222', inside)):
        db.execute('INSERT INTO region_listings(region, listing_id, land) VALUES(?,?,?)', ('latmos', lid, json.dumps({'centre': [y0, x1 + w], 'ring': ring})))
    db.commit()
    got = says.region_check('latmos', db=db, cache_dir=tmp_path, now=10.0, fetch=lambda url: json.dumps(layer).encode())
    assert got['in_area'] == [('222', ['1.Derece Doğal Sit Alanı'])]
    edge = json.loads(db.execute("SELECT land FROM region_listings WHERE listing_id='111'").fetchone()['land'])['says']
    assert edge['method'] == 'parcel_outline' and edge['areas'] == [] and edge['boundary'][0]['status'] == '1.Derece Doğal Sit Alanı'
