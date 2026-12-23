import json
from datetime import datetime, timedelta, timezone

import pytest

from orchestrator import cli, drivers, fleet, machines, projects, tui


def test_list_read_send_stop_agents(monkeypatch):
    calls = []

    def fake_herdr(machine, *args, timeout=60):
        calls.append((machine, args))
        if args[:2] == ("agent", "list"):
            if machine == "brunhild":
                return False, None, "ssh unreachable"
            return True, {"result": {"agents": [
                {"name": "aao-1", "agent": "claude", "agent_status": "idle", "pane_id": "p1", "workspace_id": "w1", "cwd": "B:\\repo", "terminal_title": "Claude"}
            ]}}, None
        if args[:2] == ("agent", "read"):
            return True, {"result": {"text": "hello world"}}, None
        if args[:2] in (("agent", "prompt"), ("agent", "send-keys"), ("agent", "stop"), ("agent", "kill"), ("workspace", "close")):
            return True, {"result": {}}, None
        return False, None, "unexpected"

    monkeypatch.setattr(machines, "herdr_machines", lambda: ([{"label": "brunhild"}], None))
    monkeypatch.setattr(drivers, "_herdr", fake_herdr)

    listed = fleet.list_agents()
    assert len(listed["agents"]) == 1
    assert listed["agents"][0]["machine"] == "local"
    assert listed["agents"][0]["name"] == "aao-1"
    assert listed["errors"] == {"brunhild": "ssh unreachable"}

    log = fleet.read_agent_log("aao-1")
    assert log == {"ok": True, "text": "hello world", "error": None}

    assert fleet.send_agent_input("aao-1", "hi")["ok"] is True
    assert fleet.send_agent_input("aao-1", "down enter", keys=True)["ok"] is True
    assert fleet.stop_agent("aao-1", kill=True, workspace_id="w1")["ok"] is True
    assert any(c[1][:2] == ("workspace", "close") for c in calls)


def test_send_types_the_prompt_once(monkeypatch):
    """A failed `agent prompt` after submission must not type the text again into the input box."""
    calls = []

    def fake_herdr(machine, *args, timeout=60):
        calls.append(args)
        if args[2] == "busy":
            return False, None, '{"error":{"code":"agent_blocked"}}'
        if args[2] == "plain":
            return (False, None, '{"error":{"code":"agent_not_found"}}') if args[0] == "agent" else (True, {}, None)
        return True, {"result": {}}, None

    monkeypatch.setattr(drivers, "_herdr", fake_herdr)
    assert fleet.send_agent_input("aao-1", "hi")["ok"] is True
    assert calls == [("agent", "prompt", "aao-1", "hi")]   # no --wait, no second copy
    calls.clear()
    assert fleet.send_agent_input("busy", "hi")["ok"] is False
    assert calls == [("agent", "prompt", "busy", "hi")]
    calls.clear()
    assert fleet.send_agent_input("plain", "hi")["ok"] is True
    assert calls == [("agent", "prompt", "plain", "hi"), ("pane", "send-text", "plain", "hi"),
                     ("pane", "send-keys", "plain", "Enter")]


def test_launch_agent_resolves_repo_and_worktree(tmp_path, monkeypatch):
    loc_file = tmp_path / "project-location.json"
    loc_file.write_text(json.dumps({
        "schema": projects.LOCATIONS_SCHEMA,
        "repos": {
            "me/demo": {
                "preferred": "local",
                "locations": [{"id": "local", "kind": "checkout", "machine": "local", "path": "B:\\demo"}],
            }
        },
    }), encoding="utf-8")
    monkeypatch.setattr(projects, "LOCATIONS_FILE", loc_file)

    calls = []

    def fake_herdr(machine, *args, timeout=60):
        calls.append((machine, args))
        if args[:2] == ("workspace", "create"):
            return True, {"result": {"workspace": {"workspace_id": "ws-1"}, "root_pane": {"pane_id": "p-1"}}}, None
        if args[:2] == ("worktree", "create"):
            return True, {"result": {"workspace": {"workspace_id": "ws-wt"}, "root_pane": {"pane_id": "p-wt"}}}, None
        if args[:2] == ("agent", "prompt"):
            return True, {"result": {}}, None
        return False, None, "unexpected"

    monkeypatch.setattr(drivers, "_herdr", fake_herdr)
    monkeypatch.setattr(drivers, "start_interactive", lambda cli_name, m, pane, extra, name=None, trust_folders=True: (name or "aao-claude-1", None, "", []))

    res = fleet.launch_agent(
        agent="claude",
        machine="local",
        repo="me/demo",
        worktree_branch="feat/test",
        issue="#42",
        prompt="Fix it",
        name="aao-custom",
    )
    assert res["ok"] is True
    assert res["cwd"] == "B:\\demo"
    assert res["workspace_id"] == "ws-wt"
    assert res["pane_id"] == "p-wt"
    assert res["agent_name"] == "aao-custom"
    prompt_call = [c for c in calls if c[1][:2] == ("agent", "prompt")][0]
    assert "GitHub issue #42" in prompt_call[1][3]
    assert "Fix it" in prompt_call[1][3]


def test_schedules_cron_and_lifecycle(tmp_path, monkeypatch):
    sched_file = tmp_path / "schedules.json"
    monkeypatch.setattr(fleet, "SCHEDULES_FILE", sched_file)

    nxt = fleet.next_cron_time("30 9 * * 1-5", datetime(2026, 11, 29, 8, 0, tzinfo=timezone.utc), tz=timezone.utc)
    # 2026-11-29 is Sunday -> next Mon is 2026-11-30 09:30
    assert nxt == datetime(2026, 11, 30, 9, 30, tzinfo=timezone.utc)
    # fields are read in the given zone: 09:30 at UTC-8 is 17:30 UTC
    pst = timezone(timedelta(hours=-8))
    assert fleet.next_cron_time("30 9 * * *", datetime(2026, 11, 29, 8, 0, tzinfo=timezone.utc), tz=pst) == \
        datetime(2026, 11, 29, 17, 30, tzinfo=timezone.utc)

    with pytest.raises(ValueError):
        fleet.next_cron_time("bad cron")
    with pytest.raises(ValueError):
        fleet.create_schedule(prompt="", targets=["local:a1"], interval_minutes=5)
    with pytest.raises(ValueError):
        fleet.create_schedule(prompt="hi", targets=[], interval_minutes=5)

    entry = fleet.create_schedule(prompt="Check queue", targets=["local:w8:pB", {"machine": "box", "target": "a2"}],
                                  interval_minutes=60)
    assert entry["enabled"] is True and entry["only_when_idle"] is False
    assert entry["targets"] == [{"machine": "local", "target": "w8:pB"}, {"machine": "box", "target": "a2"}]
    assert len(fleet.load_schedules()) == 1

    paused = fleet.set_schedule_enabled(entry["id"], False)
    assert paused["enabled"] is False
    assert fleet.tick_schedules(now=datetime.now(timezone.utc) + timedelta(hours=2)) == []

    resumed = fleet.set_schedule_enabled(entry["id"], True)
    assert resumed["enabled"] is True

    sent = []
    monkeypatch.setattr(fleet, "send_agent_input", lambda target, text, machine=None, keys=False:
                        sent.append((machine, target, text)) or {"ok": True, "error": None})
    monkeypatch.setattr(fleet, "launch_agent", lambda **kw: pytest.fail("schedules never launch agents"))
    ran = fleet.tick_schedules(now=datetime.now(timezone.utc) + timedelta(hours=2))
    assert len(ran) == 1 and ran[0]["ok"] is True
    assert sent == [("local", "w8:pB", "Check queue"), ("box", "a2", "Check queue")]
    assert fleet.load_schedules()[0]["run_count"] == 1
    assert fleet.load_schedules()[0]["last_status"] == "sent"

    assert fleet.delete_schedule(entry["id"]) is True
    assert fleet.load_schedules() == []


def test_schedule_only_when_idle_skips_busy_agents(tmp_path, monkeypatch):
    monkeypatch.setattr(fleet, "SCHEDULES_FILE", tmp_path / "schedules.json")
    monkeypatch.setattr(fleet, "list_agents", lambda machine=None: {"agents": [
        {"machine": "local", "name": "idle1", "pane_id": "p1", "status": "idle"},
        {"machine": "local", "name": "busy1", "pane_id": "p2", "status": "working"},
        {"machine": "local", "name": "done1", "pane_id": "p3", "status": "done"}], "errors": {}})
    sent = []
    monkeypatch.setattr(fleet, "send_agent_input", lambda target, text, machine=None, keys=False:
                        sent.append(target) or {"ok": True, "error": None})
    entry = fleet.create_schedule(prompt="go", targets=["local:idle1", "local:busy1", "local:p3", "local:gone"],
                                  cron="0 9 * * *", only_when_idle=True)
    res = fleet.run_schedule_now(entry["id"])
    assert sent == ["idle1", "p3"]                       # busy and missing agents get nothing
    by = {r["target"]: r for r in res["results"]}
    assert by["busy1"]["skipped"] is True and by["busy1"]["status"] == "working"
    assert by["gone"]["ok"] is False and "not running" in by["gone"]["error"]
    assert fleet.load_schedules()[0]["last_status"] == "partial"


def test_old_launch_schedule_reports_unsupported(tmp_path, monkeypatch):
    monkeypatch.setattr(fleet, "SCHEDULES_FILE", tmp_path / "schedules.json")
    fleet.save_schedules([{"id": "sched-old", "name": "old", "enabled": True, "interval_minutes": 60,
                           "spec": {"agent": "claude"}, "next_run_at": None}])
    monkeypatch.setattr(fleet, "launch_agent", lambda **kw: pytest.fail("must not launch"))
    res = fleet.run_schedule_now("sched-old")
    assert res["ok"] is False and "no longer supported" in res["error"]


def test_cli_agents_and_schedules_and_tui_machines(tmp_path, monkeypatch, capsys):
    sched_file = tmp_path / "schedules.json"
    monkeypatch.setattr(fleet, "SCHEDULES_FILE", sched_file)
    monkeypatch.setattr(fleet, "list_agents", lambda machine=None: {"agents": [{"machine": "local", "name": "a1", "agent": "claude", "status": "idle", "cwd": "B:\\x", "title": "t"}], "errors": {}})

    assert cli.main(["agents", "list", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["agents"][0]["name"] == "a1"

    monkeypatch.setattr(fleet, "open_cloud_session", lambda provider, session_id, title=None, url=None: {
        "ok": True, "reused": True, "workspace": "aao-cloud-agents", "agent_name": "cloud-kiro-deadbeef",
        "pane_id": "wC:p1", "command": "kiro-cli chat --resume-id " + session_id,
    })
    assert cli.main(["agents", "open-cloud", "kiro", "sess-1", "--json"]) == 0
    opened = json.loads(capsys.readouterr().out)
    assert opened["reused"] is True and opened["workspace"] == "aao-cloud-agents"

    assert cli.main(["schedules", "add", "--prompt", "Nightly check", "--to", "local:a1", "--every", "120",
                     "--only-when-idle", "--json"]) == 0
    created = json.loads(capsys.readouterr().out)["schedule"]
    assert cli.main(["schedules", "pause", created["id"]]) == 0
    capsys.readouterr()
    assert cli.main(["schedules", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)["schedules"]
    assert listed[0]["enabled"] is False

    agents_renderables = tui.render_agents_renderables(live_agents=fleet.list_agents(), schedules=listed)
    assert len(agents_renderables) == 5   # live, spacer, cloud, spacer, schedules
    machines_renderables = tui.render_machines_renderables({"missing": True})
    assert len(machines_renderables) == 1


def test_server_collector_and_schedule_intervals():
    from orchestrator import server
    assert server.INTERVALS == {"machines": 60, "cloud": 120, "quotas": 900, "usage": 3600}
    assert server.SCHEDULE_TICK_SECONDS == 60.0


def test_cloud_providers_are_codex_claude_kiro(monkeypatch):
    monkeypatch.setitem(machines.CLOUD_PROVIDERS, "codex", ("Codex cloud", lambda: ([], None), "codex"))
    monkeypatch.setitem(machines.CLOUD_PROVIDERS, "claude", ("Claude Code cloud", lambda: ([], "not read yet"), "claude"))
    monkeypatch.setitem(machines.CLOUD_PROVIDERS, "kiro", ("Kiro cloud sessions", lambda: (
        [machines._task("kiro", "k1", "T", "idle")], None), "kiro"))
    rows = machines.collect_cloud()
    assert [m["provider"] for m in rows] == ["codex", "claude", "kiro"]
    assert rows[1]["status"] == "unavailable" and rows[2]["counts"] == {"idle": 1}


def test_send_agents_input_multi_and_cli(monkeypatch, capsys):
    sent = []

    def fake_herdr(machine, *args, timeout=60):
        sent.append((machine, args))
        return True, {"result": {}}, None

    monkeypatch.setattr(drivers, "_herdr", fake_herdr)
    res = fleet.send_agents_input([{"machine": "local", "target": "a1"}, {"machine": "brunhild", "target": "a2"}], "hello")
    assert res["ok"] is True
    assert [(r["machine"], r["target"]) for r in res["results"]] == [("local", "a1"), ("brunhild", "a2")]
    assert sent[0][0] is None
    assert sent[1][0] == "brunhild"

    assert cli.main(["agents", "send", "a1,brunhild:a2", "status?", "--json"]) == 0
    cli_res = json.loads(capsys.readouterr().out)
    assert cli_res["ok"] is True
    assert len(cli_res["results"]) == 2


def test_open_cloud_session_reuses_or_creates_the_cloud_workspace(monkeypatch):
    calls, started = [], []
    live_agents = []

    def fake_herdr(machine, *args, timeout=60):
        calls.append(args)
        if args[:2] == ("agent", "list"):
            return True, {"result": {"agents": list(live_agents)}}, None
        if args[:2] == ("workspace", "list"):
            return True, {"result": {"workspaces": [
                {"label": "aao", "workspace_id": "wB"},
                {"label": "cloud", "workspace_id": "wOld"},
            ] + ([{"label": "aao-cloud-agents", "workspace_id": "wC"}] if have_cloud else [])}}, None
        if args[:2] == ("workspace", "create"):
            return True, {"result": {"workspace": {"workspace_id": "wC"}, "tab": {"tab_id": "wC:t1"},
                                     "root_pane": {"pane_id": "wC:p1"}}}, None
        if args[:2] == ("tab", "create"):
            return True, {"result": {"tab": {"tab_id": "wC:t2"}, "root_pane": {"pane_id": "wC:p2"}}}, None
        return True, {}, None

    monkeypatch.setattr(drivers, "_herdr", fake_herdr)
    monkeypatch.setattr(drivers, "start_interactive", lambda cli, machine, pane, args, name=None, trust_folders=True:
                        started.append((cli, pane, args, name)) or (name, None, "", []))
    real_settings = fleet.config.Settings
    monkeypatch.setattr(fleet.config, "Settings", lambda: real_settings(env={}))

    have_cloud = False
    res = fleet.open_cloud_session("kiro", "05762b6c-bf37-439b-8ea5-23fa9a3b183e", title="Remote session")
    assert res["workspace_id"] == "wC" and res["pane_id"] == "wC:p1" and res["reused"] is False
    assert any(c[:2] == ("workspace", "create") and "aao-cloud-agents" in c for c in calls)
    assert not any(c[:2] == ("tab", "create") and "wOld" in c for c in calls)
    assert ("tab", "rename", "wC:t1", "Remote session") in calls
    assert started[-1][:3] == ("kiro", "wC:p1", ["chat", "--resume-id", "05762b6c-bf37-439b-8ea5-23fa9a3b183e",
                                                 "--trust-workspace"])
    assert started[-1][3] == "cloud-kiro-9a3b183e"

    have_cloud = True
    calls.clear()
    res = fleet.open_cloud_session("claude", "session_01B", title="demo", url="https://claude.ai/code/session_01B")
    assert res["pane_id"] == "wC:p2" and not any(c[:2] == ("workspace", "create") for c in calls)
    assert started[-1][:3] == ("claude", "wC:p2", ["--cloud", "https://claude.ai/code/session_01B"])

    res = fleet.open_cloud_session("codex", "", title="Codex cloud")
    assert res["agent_name"] is None and any(c[:2] == ("pane", "run") and "codex cloud" in c for c in calls)

    live_agents.append({"name": "cloud-kiro-9a3b183e", "pane_id": "wC:p1", "workspace_id": "wC"})
    calls.clear()
    started.clear()
    res = fleet.open_cloud_session("kiro", "05762b6c-bf37-439b-8ea5-23fa9a3b183e", title="Remote session")
    assert res["reused"] is True and res["pane_id"] == "wC:p1" and res["agent_name"] == "cloud-kiro-9a3b183e"
    assert not started and not any(c[:2] in (("tab", "create"), ("workspace", "create")) for c in calls)


def test_open_cloud_session_closes_the_tab_when_start_fails(monkeypatch):
    calls = []

    def fake_herdr(machine, *args, timeout=60):
        calls.append(args)
        if args[:2] == ("agent", "list"):
            return True, {"result": {"agents": []}}, None
        if args[:2] == ("workspace", "list"):
            return True, {"result": {"workspaces": [{"label": "aao-cloud-agents", "workspace_id": "wC"}]}}, None
        if args[:2] == ("tab", "create"):
            return True, {"result": {"tab": {"tab_id": "wC:t9"}, "root_pane": {"pane_id": "wC:p9"}}}, None
        return True, {}, None

    monkeypatch.setattr(drivers, "_herdr", fake_herdr)
    monkeypatch.setattr(drivers, "start_interactive",
                        lambda *a, **k: (None, '{"error":{"code":"agent_name_taken","message":"agent name cloud-kiro-9a3b183e is already used"}}', "", []))
    real_settings = fleet.config.Settings
    monkeypatch.setattr(fleet.config, "Settings", lambda: real_settings(env={}))

    try:
        fleet.open_cloud_session("kiro", "05762b6c-bf37-439b-8ea5-23fa9a3b183e", title="Remote session")
        raise AssertionError("expected start failure")
    except RuntimeError as exc:
        assert str(exc) == "agent name cloud-kiro-9a3b183e is already used"
    assert ("tab", "close", "wC:t9") in calls
