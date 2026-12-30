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


# ---- opening the ministry's map through e-Devlet (a synthetic tab; no browser, no network) ------------------------------------------

import os
import shutil
import subprocess

import pytest

from verda.agency.registry import ResourceBlocked, TransientToolError


@pytest.fixture(autouse=True)
def door():
    says._closed.update(until=0.0, why='')               # a closed sign-in is remembered for an hour within one process


class Tab:
    """Stands in for says.Page: shows the given states one after the other (the last one stays) and answers one request."""
    opened = 0

    def __init__(self, states, answer=(200, '{"features": []}'), consent=('approved',)):
        self.states, self.answer, self.pressed, self.asked = list(states), answer, [], []
        self.consent = list(consent)

    def __call__(self):
        return self

    def __enter__(self):
        self.opened += 1
        return self

    def __exit__(self, *_):
        pass

    def state(self):
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]

    def press(self, selector):
        self.pressed.append(selector)

    def approve(self):
        self.pressed.append('consent')
        return self.consent.pop(0) if len(self.consent) > 1 else self.consent[0]

    def fetch(self, url, timeout):
        self.asked.append(url)
        return self.answer


def clock():
    """A clock that a pause moves on, so nothing really waits."""
    at = [0.0]
    return {'sleep': lambda s: at.__setitem__(0, at[0] + s), 'clock': lambda: at[0]}


def test_an_open_e_devlet_session_needs_only_the_ministrys_two_buttons():
    tab = Tab(['wait', 'home', 'home', 'wait', 'ministry', 'ministry', 'wait', 'open'])
    says.sign_in(tab, **clock())
    assert tab.pressed == ['button.btn-vatandas', 'a#social-edevlet']                    # each once, in this order
    already = Tab(['open'])
    says.sign_in(already, **clock())
    assert already.pressed == []


@pytest.mark.parametrize('states,why', [(['home', 'ministry', 'password'], 'says_password_wanted'), (['home', 'ministry', 'consent'], 'says_sign_in_timeout'),
                                        (['home'], 'says_sign_in_timeout'), (['wait'], 'says_sign_in_timeout')])
def test_a_page_that_wants_the_password_or_a_decision_is_left_to_the_owner(states, why):
    tab = Tab(states)
    with pytest.raises(says.SignInNeeded, match=why):
        says.sign_in(tab, **clock())
    assert len(tab.pressed) == len(set(tab.pressed))                                      # a page that does not move on is not pressed again and again


def test_the_owners_approved_consent_form_is_pressed_once_and_another_is_left_to_the_owner():
    tab = Tab(['home', 'ministry', 'consent', 'consent', 'consent', 'wait', 'open'], consent=['wait', 'approved', 'changed'])
    says.sign_in(tab, **clock())
    assert tab.pressed == ['button.btn-vatandas', 'a#social-edevlet', 'consent', 'consent']   # not ready, then pressed; never again after that
    asked = []
    says._closed.update(until=0.0)
    with pytest.raises(says.SignInNeeded, match='^says_consent_changed$'):
        says._get('u', page=Tab(['consent'], consent=['changed']), login=True, ask=asked.append)
    assert asked == []                                                                    # no login is spent on a form that waits for the owner
    says._closed.update(until=0.0)


@pytest.mark.skipif(not shutil.which('node'), reason='needs node')
def test_only_the_exact_consent_form_is_approved():
    base = 'https://giris.turkiye.gov.tr/OAuth2AuthorizationServer/AuthorizationController'
    good = {'url': base, 'action': base + '/SaveScope', 'button': 'Onayla', 'ready': 'complete', **says.CONSENT}
    cases = [(good, 'approved'), ({**good, 'ready': 'loading'}, 'wait'), ({**good, 'url': base + '/baska'}, 'wait'),
             ({**good, 'url': 'https://ornek.com/OAuth2AuthorizationServer/AuthorizationController'}, 'wait'),
             ({**good, 'scope': good['scope'] + ';Saglik-Bilgileri'}, 'changed'), ({**good, 'scope': 'openid Ad-Soyad'}, 'changed'),
             ({**good, 'client_id': 'baska'}, 'changed'), ({**good, 'redirect_uri': 'https://ornek.com/x'}, 'changed'),
             ({**good, 'action': 'https://ornek.com/SaveScope'}, 'changed'), ({**good, 'button': 'Reddet'}, 'changed')]
    page = """const out = [];
    for (const c of CASES) {
      let clicks = 0;
      const button = {innerText: c.button, disabled: false, hasAttribute: () => false, getClientRects: () => [1], click() { clicks++; }};
      const form = {action: c.action, querySelector: s => s.startsWith('button') ? button : s === '[name=fromAllowScopePage]' ? {} : {value: c[s.slice(6, -1)]}};
      const u = new URL(c.url), document = {readyState: c.ready, querySelector: s => s === '#loginForm' ? form : null};
      out.push([new Function('location', 'document', 'return ' + SOURCE)({origin: u.origin, pathname: u.pathname}, document), clicks]);
    }
    console.log(JSON.stringify(out));"""
    page = page.replace('CASES', json.dumps([c for c, _ in cases])).replace('SOURCE', json.dumps(says.APPROVE))
    done = subprocess.run(['node', '-e', page], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == [[want, int(want == 'approved')] for _, want in cases]


def test_a_closed_sign_in_is_no_stop_of_the_source_but_a_refusal_is():
    assert says._get('u', page=Tab(['open'])) == b'{"features": []}'
    for status, error, why in ((401, says.SignInNeeded, 'says_key_refused'), (403, ResourceBlocked, 'says_http_403'), (429, ResourceBlocked, 'says_http_429'),
                               (500, TransientToolError, 'says_server_500')):
        says._closed.update(until=0.0)
        with pytest.raises(error, match=why):
            says._get('u', page=Tab(['open'], (status, '')))
    assert not issubclass(says.SignInNeeded, ResourceBlocked)


def test_the_login_app_is_asked_once_and_only_when_allowed(monkeypatch):
    monkeypatch.setattr(says, 'sign_in', lambda tab, real=says.sign_in: real(tab, **clock()))
    asked = []
    def app(answer):
        return lambda site: asked.append(site) or answer
    closed = Tab(['password'])
    for _ in range(2):
        with pytest.raises(says.SignInNeeded, match='says_password_wanted'):
            says._get('u', page=closed, ask=app('READY'))
    assert asked == [] and closed.opened == 1                                             # not allowed to log in, and the closed door is not tried again at once
    with pytest.raises(says.SignInNeeded, match='says_password_wanted:mac_locked'):
        says._get('u', page=Tab(['password']), login=True, ask=app('mac_locked'))
    opens = Tab(['password', 'open'])
    assert says._get('u', page=opens, login=True, ask=app('READY')) == b'{"features": []}'
    assert asked == ['says', 'says'] and opens.opened == 2


def test_a_browser_that_is_not_there_is_an_error_not_an_answer():
    with pytest.raises(TransientToolError, match='says_browser_unavailable'):             # conftest refuses the real one
        says._get('u')


def test_a_layer_that_came_cut_short_never_replaces_the_copy(tmp_path):
    path = tmp_path / 'layer.json'
    three = [area('1.Derece Doğal Sit Alanı'), area('2.Derece Doğal Sit Alanı'), area('3.Derece Doğal Sit Alanı')]
    answer = lambda **data: (lambda url: json.dumps(data).encode())
    says.download(path, answer(features=three, numberMatched=3), says.BBOX)
    before = path.read_text()
    for bad, why in ((answer(features=three[:2], numberMatched=3), 'says_layer_cut_short'), (answer(features=three[:1]), 'says_layer_shrank_3_to_1'),
                     (answer(features=[]), 'says_layer_shrank_3_to_0'), (answer(error='x'), 'says_layer_unreadable')):
        with pytest.raises((TransientToolError, ValueError), match=why):
            says.download(path, bad, says.BBOX)
        assert path.read_text() == before and [f.name for f in tmp_path.iterdir()] == ['layer.json']
    says.download(path, answer(features=three[:2], numberMatched=2), says.BBOX)            # one area less is a change, not a fault
    assert len(says.saved_layer(path)[0]['features']) == 2


def test_the_last_copy_answers_with_its_date_while_the_door_is_closed(tmp_path):
    path = tmp_path / 'layer.json'
    def closed(url):
        raise says.SignInNeeded('says_password_wanted')
    with pytest.raises(says.SignInNeeded):                                                 # nothing was ever read: no answer is made up
        says.current_layer(path, 5e9, closed)
    path.write_text(json.dumps(layer_of(area('2.Derece Doğal Sit Alanı'))))
    os.utime(path, (1000, 1000))
    data, as_of, origin, why = says.current_layer(path, 1000 + 3 * 86400, closed)
    assert (len(data['features']), as_of, origin, why) == (1, 1000, 'saved_copy', 'says_password_wanted')
    assert says.current_layer(path, 1000 + 3600, lambda url: 1 / 0)[2:] == ('live', None)  # the day's copy: nobody is asked
    assert says.current_layer(path, 5e9, lambda url: 1 / 0, closed='says_http_403')[2:] == ('saved_copy', 'says_http_403')
    live = lambda url: json.dumps(layer_of(area('1.Derece Doğal Sit Alanı'))).encode()
    assert says.current_layer(path, 1000 + 3600, live, renew=True)[2:] == ('live', None)
    assert 'Derece' in path.read_text() and says.saved_layer(path)[0]['features'][0]['properties']['SitDurum'].startswith('1')


def region_store(tmp_path, **lands):
    from verda.agency import regions
    db = regions.region_db(tmp_path / 'regions.sqlite')
    for lid, land in lands.items():
        db.execute('INSERT INTO region_listings(region, listing_id, land) VALUES(?,?,?)', ('latmos', lid.strip('_'), json.dumps(land)))
    db.commit()
    return db


def test_one_download_renews_datcas_copy_too(tmp_path):
    db, datca = region_store(tmp_path, _111={'centre': [36.75, 27.55]}), tmp_path / 'datca.json'
    far = area('3.Derece Doğal Sit Alanı', 28.5, 28.6, 37.4, 37.5)                         # inside the region's box, outside Datça's
    fetch = lambda url: json.dumps(layer_of(area('1.Derece Doğal Sit Alanı'), far)).encode()
    got = says.region_check('latmos', db=db, cache_dir=tmp_path, fetch=fetch, also=datca)
    assert got['layer_areas'] == 2 and got['why'] is None and got['stopped'] is None
    copy, saved_at = says.saved_layer(datca)
    assert [f['properties']['SitDurum'] for f in copy['features']] == ['1.Derece Doğal Sit Alanı'] and saved_at == pytest.approx(got['as_of'], abs=1)
    # a copy that is not from the live layer renews nothing
    os.utime(says.region_layer_path('latmos', tmp_path), (1000, 1000))
    os.utime(datca, (900, 900))
    def closed(url):
        raise says.SignInNeeded('says_password_wanted:mac_locked')
    got = says.region_check('latmos', db=db, cache_dir=tmp_path, fetch=closed, also=datca)
    assert got['checked'] == 1 and got['as_of'] == 1000 and got['why'] == 'says_password_wanted:mac_locked' and datca.stat().st_mtime == 900


def test_a_refusal_by_the_ministry_is_reported_and_the_copy_still_answers(tmp_path):
    db = region_store(tmp_path, _111={'centre': [36.75, 27.55]})
    def refused(url):
        raise ResourceBlocked('says_http_403')
    with pytest.raises(ResourceBlocked):
        says.region_check('latmos', db=db, cache_dir=tmp_path, fetch=refused)
    path = says.region_layer_path('latmos', tmp_path)
    path.write_text(json.dumps(layer_of(area('1.Derece Doğal Sit Alanı'))))
    os.utime(path, (1000, 1000))
    got = says.region_check('latmos', db=db, cache_dir=tmp_path, fetch=refused)
    assert got['checked'] == 1 and got['stopped'] == got['why'] == 'says_http_403'
    # the next round is told that the source is stopped: nobody is asked, and it is not a new stop
    got = says.region_check('latmos', db=db, cache_dir=tmp_path, fetch=lambda url: 1 / 0, closed='channel_stop:says_http_403')
    assert got['checked'] == 1 and got['stopped'] is None and got['why'] == 'channel_stop:says_http_403'


def test_the_login_app_is_spent_on_the_layer_only_when_the_copy_is_old(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(says, '_get', lambda url, timeout=60, *, login=False: seen.append(login) or json.dumps(layer_of(area('1.Derece Doğal Sit Alanı'))).encode())
    db, path = region_store(tmp_path), says.region_layer_path('latmos', tmp_path)
    says.region_check('latmos', db=db, cache_dir=tmp_path)                                  # no copy yet
    for days in (2, 8):
        at = says.time.time() - days * 86400
        os.utime(path, (at, at))
        says.region_check('latmos', db=db, cache_dir=tmp_path)
    assert seen == [True, False, True]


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
    assert land['says'] == {'checked_at': 10.0, 'layer_as_of': got['as_of'], 'method': 'parcel_centre', 'areas': []}


def test_the_owners_login_check_reads_the_whole_layer_and_reopens_only_when_asked(tmp_path, capsys):
    from verda.agency import commands
    from test_facts import python_listing_store as make
    store, _ = make(tmp_path, [listing_payload()])
    layer = json.dumps(layer_of(area('2.Derece Doğal Sit Alanı'))).encode()
    ask = lambda fetch, **more: commands.says_login(store, fetch=fetch, cache_dir=tmp_path, **more)
    assert ask(lambda url: layer) == 0 and says.copy_day(store) is not None
    assert '1 alan' in capsys.readouterr().out
    def closed(url):
        raise says.SignInNeeded('says_password_wanted:daily_limit')
    assert ask(closed) == 1                                                                 # today's copy does not hide that the door is closed
    assert 'günlük giriş hakkı' in capsys.readouterr().out
    with store.transaction() as con:
        con.execute("INSERT INTO source_incidents(id,resource,mode,reason,state,created_at) VALUES('i1','says','local','says_http_403','open',1)")
        con.execute("INSERT OR REPLACE INTO resources(key, halted) VALUES('says', 'says_http_403')")
    assert ask(lambda url: 1 / 0) == 1 and stopped(store) == 'says_http_403'                # a stopped source is not even asked without --resume
    assert ask(lambda url: layer, resume=True) == 0 and stopped(store) is None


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


def test_an_answer_about_another_parcel_is_not_written(tmp_path):
    """The listing's parcel is corrected while the layer is being read: the old parcel's answer must not land on the new one."""
    db = region_store(tmp_path, _111={'centre': [36.75, 27.55], 'parcel_url': 'https://parselsorgu.tkgm.gov.tr/#ara/idari/1/2/3'})
    class Db:
        def execute(self, sql, args=()):
            if sql.startswith('UPDATE'):
                db.execute("UPDATE region_listings SET land=json_set(land, '$.parcel_url', 'https://parselsorgu.tkgm.gov.tr/#ara/idari/1/2/9')")
            return db.execute(sql, args)
        def commit(self):
            db.commit()
    says.region_check('latmos', db=Db(), cache_dir=tmp_path, fetch=lambda url: json.dumps(layer_of(area('1.Derece Doğal Sit Alanı'))).encode())
    assert 'says' not in json.loads(db.execute('SELECT land FROM region_listings').fetchone()['land'])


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
