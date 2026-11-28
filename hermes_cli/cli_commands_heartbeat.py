"""/heartbeat for the classic CLI: the /heartbeat form of /loop (``hermes_cli.heartbeat.set_heartbeat_loop``)."""

from __future__ import annotations

from hermes_cli.cli_commands_session_tools import _command_arg, _cp, _dim_line, _t


class CLIHeartbeatCommandsMixin:
    """``/heartbeat`` (``/hb``) on ``HermesCLI``; the loop and heartbeat managers come from ``CLILoopsMixin``."""

    def _handle_heartbeat_command(self, cmd: str) -> None:
        """Dispatch /heartbeat, the /heartbeat form of /loop: ``/heartbeat every 10m <prompt>`` sets the
        session's loop (first wakeup after one interval, no tick budget); status / pause / resume / clear
        act on it, or on a heartbeat saved before the fold (its own row and watchdog)."""
        from hermes_cli.heartbeat import format_interval, heartbeat_target
        arg = _command_arg(cmd)
        lower = arg.lower()
        mgr = self._session_manager(self._get_heartbeat_manager, _t("heartbeat.label"))
        if mgr is None:
            return
        target = heartbeat_target(self._get_loop_manager(), mgr)
        if not arg or lower == "status":
            _cp(f"  {(target or mgr).status_line()}")
        elif lower == "pause":
            state = target.pause() if target else None
            _cp(f"  {_t('heartbeat.paused', prompt=state.prompt)}" if state
                else _dim_line(_t("heartbeat.none_set")))
        elif lower == "resume":
            state = target.resume() if target else None
            if state is None:
                _cp(_dim_line(_t("heartbeat.none_to_resume")))
            else:
                if target is mgr:
                    self._start_heartbeat_watchdog()
                _cp(f"  {_t('heartbeat.resumed', interval=format_interval(state.interval_seconds), prompt=state.prompt)}")
        elif lower in {"clear", "stop", "off"}:
            _cp(f"  {_t('heartbeat.cleared')}" if target and target.clear() else _dim_line(_t("heartbeat.none_set")))
        else:
            self._heartbeat_set(mgr, arg)

    def _heartbeat_set(self, mgr, arg: str) -> None:
        """Set: ``/heartbeat every 10m <prompt>`` (also accepts ``10m <prompt>``), written as the session's loop."""
        from hermes_cli.heartbeat import parse_interval, format_interval, set_heartbeat_loop
        tokens = arg.split(None, 2)
        interval = None
        prompt = ""
        if tokens and tokens[0].lower() == "every" and len(tokens) >= 2:
            interval = parse_interval(f"every {tokens[1]}")
            prompt = tokens[2] if len(tokens) > 2 else ""
        elif tokens:
            interval = parse_interval(tokens[0])
            prompt = arg[len(tokens[0]):].strip() if interval and interval > 0 else ""
        if interval is None:
            return _cp(f"  {_t('heartbeat.usage')}", _dim_line(_t("heartbeat.usage_also")))
        if interval < 0:
            from hermes_cli.heartbeat import MIN_INTERVAL_SECONDS
            return _cp(f"  {_t('heartbeat.interval_too_small', min_seconds=MIN_INTERVAL_SECONDS)}")
        if not prompt.strip():
            return _cp(f"  {_t('heartbeat.prompt_required')}")
        loop_mgr = self._session_manager(self._get_loop_manager, _t("loop.label"))
        if loop_mgr is None:
            return
        try:
            state, replaced = set_heartbeat_loop(loop_mgr, mgr, prompt, interval)
        except ValueError as exc:
            return _cp(f"  {_t('heartbeat.invalid_label')}: {exc}")
        _cp(f"  {_t('heartbeat.set', interval=format_interval(state.interval_seconds), prompt=state.prompt)}",
            *([_dim_line("(replaced the previous loop for this session)")] if replaced else []),
            _dim_line(_t("heartbeat.set_note")))
