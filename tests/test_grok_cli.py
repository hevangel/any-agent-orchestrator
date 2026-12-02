"""Grok Build CLI (agents.json `grok`): command templates, startup trust screen, busy markers, quota command."""

from orchestrator import drivers, quotas

TRUST = "Do you trust the contents of this directory?\n  Yes, proceed   y\n  No, quit   n"


def test_headless_and_permission_flags():
    assert drivers.build_command("grok", "hi", permission="auto")[0] == ["grok", "--permission-mode", "auto", "-p", "hi"]
    assert drivers.build_command("grok", "hi", permission="yolo")[0] == ["grok", "--always-approve", "-p", "hi"]
    assert drivers.model_args("grok", "grok-4") == ["-m", "grok-4"]


def test_trust_screen_answered_even_when_herdr_reports_idle(monkeypatch):
    screens, sent = [TRUST, "> "], []

    def fake(machine, *args, timeout=60):
        if args[:2] == ("pane", "read"):
            return True, {"result": {"text": screens.pop(0)}}, None
        if args[:2] == ("pane", "send-keys"):
            sent.append(args[3:])
        return True, {}, None

    monkeypatch.setattr(drivers, "_herdr", fake)
    monkeypatch.setattr(drivers.time, "sleep", lambda s: None)
    monkeypatch.setattr(drivers, "_text", lambda d: ((d or {}).get("result") or {}).get("text", ""))
    assert drivers.answer_visible_forms("grok", None, "p1") == (True, ["folder-trust"], "> ")
    assert sent == [("y",)]
    screens[:] = [TRUST]
    ok, answered, _ = drivers.answer_visible_forms("grok", None, "p1", trust_folders=False)
    assert not ok and answered == []


def test_busy_marker_turns_idle_into_working(monkeypatch):
    monkeypatch.setattr(drivers, "_herdr", lambda m, *a, timeout=60: (True, {"result": {"text": "Ctrl+c:cancel"}}, None))
    monkeypatch.setattr(drivers, "_text", lambda d: d["result"]["text"])
    assert drivers.screen_status("grok", "idle", None, "p1") == "working"
    assert drivers.screen_status("claude", "idle", None, "p1") == "idle"


def test_grok_usage_json():
    row = quotas.from_grok_usage({"status": "ok", "plan": "Plus", "period": "weekly", "usedPercent": 55.0,
                                  "resetsAt": "2026-12-04T05:47:07Z"})
    (w,) = row["windows"]
    assert (row["plan"], w["name"], w["used_pct"], w["resets_at"]) == ("Plus", "weekly", 55.0, "2026-12-04T05:47:07Z")
    team = quotas.from_grok_usage({"status": "managedByTeam"})
    assert not team["windows"] and team["status"] == "unavailable"


from orchestrator.quotas import collect_command_accounts as real_collect_command_accounts  # noqa: E402

USAGE = '{"status":"ok","plan":"Plus","period":"weekly","usedPercent":40.0,"resetsAt":"2026-12-04T05:47:07Z","partialFailure":null}'


def test_grok_command_row_replaces_the_quota_cli_row(monkeypatch, tmp_path):
    import orchestrator.config as config
    ran = []
    monkeypatch.setattr(quotas, "_run", lambda argv, timeout=60, env=None: ran.append(argv) or (True, USAGE, None))
    monkeypatch.setattr(quotas, "command_executable", lambda spec, binary: "/opt/grok/bin/grok")
    monkeypatch.setattr(config, "accounts", lambda settings=None: [])
    monkeypatch.setenv("AAO_QUOTA_SCREEN_AGENTS", "grok")
    old = {"provider": "grok", "source": "quota-cli", "windows": [{"name": "weekly"}]}
    errors = {}
    rows = real_collect_command_accounts([old], errors)
    assert ran == [["/opt/grok/bin/grok", "usage", "--json"]] and not errors
    (row,) = rows
    assert (row["source"], row["plan"], row["windows"][0]["used_pct"]) == ("grok-usage", "Plus", 40.0)


def test_official_install_folder_is_searched_before_path(monkeypatch, tmp_path):
    exe = tmp_path / ("grok.exe" if quotas.os.name == "nt" else "grok")
    exe.write_text("")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", "")
    found = quotas.command_executable({"search_paths": [str(tmp_path)]}, "grok")
    assert found and quotas.os.path.normcase(found) == quotas.os.path.normcase(str(exe))
