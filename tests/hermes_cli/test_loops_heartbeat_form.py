"""/heartbeat folded into /loop: the heartbeat form writes a loop, and a heartbeat saved before the fold
stays reachable (and keeps its own row) through /loop's controls."""

from __future__ import annotations

import time

import pytest


@pytest.fixture
def hermes_home(tmp_path, monkeypatch):
    from pathlib import Path

    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(home))
    from hermes_cli import goals

    goals._DB_CACHE.clear()
    yield home
    goals._DB_CACHE.clear()


def test_heartbeat_form_is_the_sessions_loop_with_heartbeat_cadence(hermes_home):
    from hermes_cli.heartbeat import HeartbeatManager, set_heartbeat_loop
    from hermes_cli.loops import LoopManager, dispatch_loop_command, parse_loop_args

    assert parse_loop_args("1.5h summarize the inbox")["interval_seconds"] == 5400
    assert parse_loop_args("every 10min check CI")["interval_seconds"] == 600

    regular = LoopManager("s1")
    dispatch_loop_command(regular, "5m watch the deploy")
    _state, replaced = set_heartbeat_loop(LoopManager("s1"), HeartbeatManager("s1"), "check CI", 600)
    assert replaced  # one recurring prompt per session

    mgr = LoopManager("s1")
    assert mgr.state.is_heartbeat and mgr.state.interval_seconds == 600 and mgr.state.max_ticks == 0
    assert not mgr.is_due()  # first wakeup one interval out, as /heartbeat did
    assert mgr.is_due(time.time() + 601)
    mgr.state.next_due_at = time.time() - 1
    wakeup = mgr.fire_tick()
    assert wakeup.startswith("[Heartbeat — recurring instruction, fires every 10m]") and "check CI" in wakeup
    # The heartbeat text never teaches LOOP_COMPLETE, so a reply carrying it does not end the heartbeat.
    assert mgr.complete_tick("done\nLOOP_COMPLETE")["status"] == "active"
    assert "Heartbeat (active, every 10m" in dispatch_loop_command(LoopManager("s1"), "status")["output"]
    assert dispatch_loop_command(LoopManager("s1"), "off")["output"] == "✓ Loop stopped."
    assert not LoopManager("s1").has_loop()


def test_heartbeat_saved_before_the_fold_is_driven_by_loop_controls(hermes_home):
    from hermes_cli.heartbeat import HeartbeatManager, HeartbeatState, load_heartbeat, save_heartbeat
    from hermes_cli.loops import LoopManager, dispatch_loop_command

    # The row exactly as main's HeartbeatManager.set wrote it.
    save_heartbeat("s2", HeartbeatState(prompt="ping the queue", interval_seconds=120, created_at=time.time() - 300))

    def loop(arg):
        return dispatch_loop_command(LoopManager("s2"), arg, legacy=HeartbeatManager("s2"))

    assert "♥ Heartbeat (every 2m" in loop("status")["output"]
    assert HeartbeatManager("s2").due_prompt() is not None  # still fires through its own engine
    assert loop("pause")["legacy"] == "pause" and load_heartbeat("s2").status == "paused"
    assert loop("resume")["legacy"] == "resume" and load_heartbeat("s2").status == "active"
    # A regular /loop set beside it leaves the saved heartbeat alone, as main did.
    loop("5m watch the deploy")
    assert load_heartbeat("s2").status == "active" and LoopManager("s2").has_loop()
    assert loop("stop")["output"] == "✓ Loop stopped."
    assert loop("stop")["output"] == "✓ Heartbeat stopped." and load_heartbeat("s2") is None
