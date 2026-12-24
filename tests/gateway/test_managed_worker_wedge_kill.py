"""T1 — owner wedge kill: a worker that says hello and then goes dark is killed by the
owner's wedge watchdog (agent.gateway_timeout, bridged to HERMES_AGENT_TIMEOUT), not left
to run forever. The turn settles 'unknown' and the board loss is recorded as
managed_worker_wedged. The fake worker's sleep is 600 s: any kill within ~10 s can only
come from the owner's window, never from the child ending on its own."""
import asyncio
import dataclasses
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from tests.fixtures.storage_seed import seed_session
from tests.gateway.fixtures.storage_handles import storage_handle

from gateway import session_kanban
from gateway import session_managed_worker as managed
from gateway.session_authority import LiveSession, SessionAuthority, admission_row
from gateway.session_contract import SessionActor, SessionRef, Submission
from gateway.session_policy import build_policy

CHILD = """import json, sys, time, psutil
from hermes_cli.process_identity import worker_birth
me = psutil.Process()
print(json.dumps({'type': 'hello', 'pid': me.pid, 'birth': worker_birth(me),
                  'ancestors': [p.pid for p in me.parents()[:3]]}), flush=True)
time.sleep(600)  # wedge: no frame ever follows the hello
"""


def _authority(tmp_path, monkeypatch):
    """A real authority whose next managed turn's child says hello, then goes dark."""
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    db = storage_handle(tmp_path)
    seed_session(db, 's', 'test')
    runner = SimpleNamespace(_draining=False, _cached_agent_for=lambda route: None,
                             _adapter_for_source=lambda source: None)
    authority = SessionAuthority(runner, profile_id='owned', instance_id='i',
                                 epoch=db.runtime.begin_epoch(instance_id='i'), persistence=storage_handle(tmp_path))
    authority.sessions['s'] = LiveSession(SimpleNamespace(platform=None, user_id='human', chat_id='c'), 'route')
    actor = SessionActor('human', 'owned', frozenset({'session:submit', 'session:control'}), 'cli')
    ref = SessionRef('owned', 's')
    monkeypatch.setattr(authority, '_schedule', lambda ref: None)

    spawned = []

    class Child(subprocess.Popen):
        def __init__(self, args, **kw):
            super().__init__([sys.executable, '-c', CHILD], **kw)
            spawned.append(self)

    monkeypatch.setattr(managed.subprocess, 'Popen', Child)
    policy = build_policy({'cwd': str(tmp_path), 'model': 'm'}, {}, profile_terminal=False)
    policy = dataclasses.replace(policy, kanban_json='{"task_id": "t"}')

    async def claim():
        await authority.submit(actor, Submission('turn', ref, {'text': 'go'}, 'queue'))
        return admission_row(db.admissions.claim(epoch=authority.epoch, session_id='s'))

    return authority, ref, policy, claim, spawned, db


@pytest.mark.platforms("linux")
@pytest.mark.spawns_gateway_lookalike  # spawns + reaps its own stub worker child
def test_wedged_worker_is_killed_and_settles_unknown(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_AGENT_TIMEOUT', '1')  # the 1 s wedge window
    authority, ref, policy, claim, spawned, db = _authority(tmp_path, monkeypatch)

    losses = []
    monkeypatch.setattr(session_kanban, 'record_worker_loss',
                        lambda pol, reason, *a, **kw: losses.append(reason))

    async def scenario():
        row = await claim()
        authority.executing[ref.session_id] = row['generation']  # as the drain stamps it
        started = time.monotonic()
        with pytest.raises(managed.ManagedExecutionUnknown):
            async with asyncio.timeout(10):  # the wedge fires in ~1 s; the child sleeps 600 s
                await managed.execute_managed(authority, ref, row, policy)
        await asyncio.gather(*authority._mutation_tasks)
        return row, time.monotonic() - started

    with db:
        row, elapsed = asyncio.run(scenario())

    assert elapsed < 10  # killed by the owner's window, not the child's 600 s sleep
    assert spawned and spawned[0].poll() is not None  # the wedged child was reaped
    assert losses == ['managed_worker_wedged']
    with sqlite3.connect(tmp_path / 'state.db') as ledger:
        status = ledger.execute('SELECT status FROM session_admissions WHERE admission_id=?',
                                (row['admission_id'],)).fetchone()[0]
    assert status == 'unknown'  # admission settled, not left 'started'