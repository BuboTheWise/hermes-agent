"""T2 — dead worker EOF (regression): a worker that says hello and then dies (exit 1) must still
settle through the EXISTING dead-worker path after the Part 1a ``next_frame`` reader-thread change —
not the new wedge path. ``ManagedExecutionUnknown`` surfaces within seconds, a ``worker_lost`` note
attaches to the card's run on the board, the attempt's run stays booked, and the admission settles to
'unknown'. The fake worker's hello is the last thing it ever sends, so any settlement inside ~5 s can
only be the EOF path — never the wedge window (default 1800 s)."""
import asyncio
import dataclasses
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from types import SimpleNamespace

import pytest

from tests.fixtures.storage_seed import seed_session
from tests.gateway.fixtures.storage_handles import storage_handle

from gateway import session_managed_worker as managed
from gateway.session_authority import LiveSession, SessionAuthority, admission_row
from gateway.session_contract import SessionActor, SessionRef, Submission
from gateway.session_policy import build_policy
from hermes_cli import kanban_db as kb
from hermes_cli.kanban_db_connect import connect

CHILD = """import json, sys, psutil
from hermes_cli.process_identity import worker_birth
me = psutil.Process()
print(json.dumps({'type': 'hello', 'pid': me.pid, 'birth': worker_birth(me),
                  'ancestors': [p.pid for p in me.parents()[:3]]}), flush=True)
sys.stdin.readline()  # take the bootstrap so its pipe is consumed, then die: the owner reads EOF
sys.exit(1)
"""


def _authority(tmp_path, monkeypatch):
    """A real authority whose next managed worker says hello, then dies with exit code 1, against a
    real card board (one ready task claimed into a running run) the loss note can attach to."""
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

    # Real card board: one task, ready, then claimed — a run row exists before the worker dies.
    monkeypatch.setenv('HERMES_KANBAN_HOME', str(tmp_path / 'kanban'))
    monkeypatch.delenv('HERMES_KANBAN_DB', raising=False)
    kb.create_board('owned')
    board_db = str(kb.kanban_db_path(board='owned'))
    with closing(connect(board='owned')) as conn:
        task_id = kb.create_task(conn, title='Dead EOF', assignee='default')
        kb.recompute_ready(conn)
        task = kb.claim_task(conn, task_id)
    policy = build_policy({'cwd': str(tmp_path), 'model': 'm'}, {}, profile_terminal=False)
    policy = dataclasses.replace(policy, kanban_json=json.dumps({
        'task_id': task.id, 'run_id': task.current_run_id, 'claim_lock': task.claim_lock, 'db': board_db,
    }))

    async def claim():
        await authority.submit(actor, Submission('turn', ref, {'text': 'go'}, 'queue'))
        return admission_row(db.admissions.claim(epoch=authority.epoch, session_id='s'))

    return authority, ref, policy, claim, spawned, db, task, board_db


@pytest.mark.platforms("linux")
@pytest.mark.spawns_gateway_lookalike  # spawns + reaps its own stub worker child
def test_dead_worker_eof_settles_unknown_and_notes_the_run(tmp_path, monkeypatch):
    authority, ref, policy, claim, spawned, db, task, board_db = _authority(tmp_path, monkeypatch)

    async def scenario():
        row = await claim()
        authority.executing[ref.session_id] = row['generation']  # as the drain stamps it
        with pytest.raises(managed.ManagedExecutionUnknown):
            async with asyncio.timeout(5):  # dead on arrival: EOF settles fast, well inside 5 s
                await managed.execute_managed(authority, ref, row, policy)
        await asyncio.gather(*authority._mutation_tasks)
        return row

    with db:
        row = asyncio.run(scenario())

    assert spawned and spawned[0].poll() is not None  # the dead child was reaped
    with sqlite3.connect(board_db) as board:
        lost = board.execute(
            "SELECT payload FROM task_events WHERE task_id=? AND run_id=? AND kind='worker_lost'",
            (task.id, task.current_run_id)).fetchall()
        booked = board.execute("SELECT status FROM task_runs WHERE id=?",
                               (task.current_run_id,)).fetchone()
    assert lost, 'a worker_lost note must attach to the run'
    reasons = [json.loads(payload).get('reason') for payload, in lost]
    assert 'managed_worker_wedged' not in reasons  # the EOF path, not the new wedge path
    assert booked is not None  # the attempt's run is booked
    with sqlite3.connect(tmp_path / 'state.db') as ledger:
        status = ledger.execute('SELECT status FROM session_admissions WHERE admission_id=?',
                                (row['admission_id'],)).fetchone()[0]
    assert status == 'unknown'  # admission settled, not left 'started'
