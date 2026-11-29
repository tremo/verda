"""Neon over the local Antigravity app; the app, its CLI and Telegram are faked."""
import json
import subprocess

import pytest

from verda.agency import neon, telegram
from test_telegram import paired


def test_hub_takes_the_running_apps_address_and_never_a_dead_one(tmp_path):
    (tmp_path / 'hub_1.json').write_text(json.dumps({'pid': 1, 'httpPort': 5001, 'csrfToken': 'old'}))
    with pytest.raises(neon.Unavailable):
        neon.hub(tmp_path, alive=lambda pid: False)
    assert neon.hub(tmp_path, alive=lambda pid: True) == ('127.0.0.1:5001', 'old')


def test_start_sends_the_rules_and_context_to_neon_high_through_agentapi():
    seen = {}
    def run(args, env, **kw):
        seen.update(args=args, env=env)
        return subprocess.CompletedProcess(args, 0, json.dumps({'response': {'newConversation': {'conversationId': 'c1'}}}), '')
    assert neon.start('en ucuz hangisi?', 'özet', locate=lambda: ('127.0.0.1:9', 't'), run=run) == 'c1'
    assert seen['args'][1:3] == ['agentapi', 'new-conversation'] and f'--model={neon.MODEL}' in seen['args']
    assert 'Yalnızca okursun' in seen['args'][-1] and 'en ucuz hangisi?' in seen['args'][-1]
    assert seen['env']['ANTIGRAVITY_LS_ADDRESS'] == '127.0.0.1:9'


def test_reply_waits_for_idle_and_takes_the_last_answer_after_the_question(monkeypatch):
    answers = {'GetCascadeTrajectory': {'status': 'CASCADE_RUN_STATUS_RUNNING'},
               'GetCascadeTrajectorySteps': {'steps': [{'type': 'CORTEX_STEP_TYPE_PLANNER_RESPONSE', 'plannerResponse': {'response': 'eski'}},
                                                       {'type': 'CORTEX_STEP_TYPE_SYSTEM_MESSAGE'},
                                                       {'type': 'CORTEX_STEP_TYPE_PLANNER_RESPONSE', 'plannerResponse': {'response': 'yeni'}}]}}
    monkeypatch.setattr(neon, 'rpc', lambda method, body, **kw: answers[method])
    assert neon.reply('c1', 1) == ('busy', None)
    answers['GetCascadeTrajectory'] = {'status': 'CASCADE_RUN_STATUS_IDLE'}
    assert neon.reply('c1', 1) == ('done', 'yeni')
    assert neon.reply('c1', 3) == ('empty', None)


def test_telegram_neon_prefix_starts_then_continues_one_conversation(tmp_path, monkeypatch):
    store, _, api, clock, bridge = paired(tmp_path, monkeypatch)
    calls = []
    monkeypatch.setattr(neon, 'start', lambda text, context: calls.append(('start', text)) or 'c1')
    monkeypatch.setattr(neon, 'send', lambda conv, text: calls.append(('send', conv, text)))
    monkeypatch.setattr(neon, 'steps_count', lambda conv: 4)
    replies = iter([('busy', None), ('done', 'merhaba'), ('done', 'ikinci')])
    monkeypatch.setattr(neon, 'reply', lambda conv, since: next(replies))
    api.say(10, 'Neon: selam')
    bridge.poll()
    bridge.tick()
    bridge.tick()
    assert calls == [('start', 'selam')] and api.texts()[-1] == 'Neon: merhaba'
    api.say(11, 'neon: devam')
    bridge.poll()
    bridge.tick()
    assert calls[-1] == ('send', 'c1', 'devam') and api.texts()[-1] == 'Neon: ikinci'
    assert telegram.load_state(store)['neon']['since'] == 4


def test_telegram_neon_says_so_when_antigravity_is_closed(tmp_path, monkeypatch):
    store, _, api, clock, bridge = paired(tmp_path, monkeypatch)
    def closed(text, context):
        raise neon.Unavailable('antigravity_closed')
    monkeypatch.setattr(neon, 'start', closed)
    api.say(10, 'neon: selam')
    bridge.poll()
    assert 'Antigravity uygulaması açık olmalı' in api.texts()[-1]
    assert not telegram.load_state(store)['neon'].get('waiting')
