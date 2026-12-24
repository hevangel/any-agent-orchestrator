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
    assert len(agents_renderables) == 3   # Running Agents, spacer, schedules
    machines_renderables = tui.render_machines_renderables({"missing": True})
    assert len(machines_renderables) == 1


def test_server_collector_and_schedule_intervals():
    from orchestrator import server
    assert server.INTERVALS == {"machines": 60, "cloud": 120, "quotas": 900, "usage": 3600}
    assert server.SCHEDULE_TICK_SECONDS == 60.0


def test_cloud_providers(monkeypatch):
    monkeypatch.setitem(machines.CLOUD_PROVIDERS, "codex", ("Codex cloud", lambda: ([], None), "codex"))
    monkeypatch.setitem(machines.CLOUD_PROVIDERS, "claude", ("Claude Code cloud", lambda: ([], "not read yet"), "claude"))
    monkeypatch.setitem(machines.CLOUD_PROVIDERS, "kiro", ("Kiro cloud sessions", lambda: (
        [machines._task("kiro", "k1", "T", "idle")], None), "kiro"))
    rows = machines.collect_cloud()
    assert [m["provider"] for m in rows] == ["codex", "claude", "kiro", "antigravity"]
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


def test_one_off_waits_independently_and_does_not_repeat(tmp_path, monkeypatch):
    path = tmp_path / "schedules.json"
    now = datetime(2030, 2, 3, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(fleet, "_now", lambda: now)
    states = {("local", "a"): "idle", ("local", "b"): "working"}
    monkeypatch.setattr(fleet, "_agent_statuses", lambda _: states)
    sent = []
    monkeypatch.setattr(fleet, "send_agent_input",
                        lambda target, prompt, machine: sent.append(target) or {"ok": True})
    entry = fleet.create_schedule("test", ["a", "b", "a"], after_minutes=15, wait_for_idle=True, path=path)
    due = now + timedelta(minutes=15)
    assert fleet.tick_schedules(now=due - timedelta(seconds=1), path=path) == []
    fleet.tick_schedules(now=due, path=path)
    assert sent == ["a"]
    assert fleet.load_schedules(path)[0]["last_status"] == "Waiting for idle (1 pending)"
    states.clear()
    fleet.tick_schedules(now=due + timedelta(minutes=1), path=path)
    assert sent == ["a"]
    states[("local", "b")] = "done"
    fleet.tick_schedules(now=due + timedelta(minutes=2), path=path)
    assert sent == ["a", "b"]
    final, = fleet.load_schedules(path)
    assert not final["enabled"] and final["next_run_at"] is None and final["last_status"] == "sent"
    assert not fleet.tick_schedules(now=due + timedelta(days=1), path=path)
    with pytest.raises(ValueError, match="finished"):
        fleet.run_schedule_now(entry["id"], path)
    with pytest.raises(ValueError, match="finished"):
        fleet.set_schedule_enabled(entry["id"], True, path)
    assert sent == ["a", "b"]


def test_one_off_local_datetime_pause_and_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(fleet, "SCHEDULES_FILE", tmp_path / "schedules.json")
    target = "cloud:claude:session_123"
    when = "2034-11-09T08:05"
    assert cli.main(["schedules", "add", "--prompt", "test", "--to", target, "--at", when, "--json"]) == 0
    entry = json.loads(capsys.readouterr().out)["schedule"]
    expected = datetime.fromisoformat(when).astimezone(timezone.utc).isoformat()
    assert entry["next_run_at"] == expected
    fleet.set_schedule_enabled(entry["id"], False)
    assert fleet.set_schedule_enabled(entry["id"], True)["next_run_at"] == expected
    sent = []
    monkeypatch.setattr(fleet, "send_agent_input",
                        lambda target, text, machine: sent.append((machine, target)) or {"ok": True})
    fleet.run_schedule_now(entry["id"])
    assert sent == [("cloud", "claude:session_123")]
    assert not fleet.tick_schedules(datetime.fromisoformat(expected))


@pytest.mark.parametrize("settings", [
    {"after_minutes": -1}, {"after_minutes": 0.5}, {"after_minutes": 2, "cron": "* * * * *"},
    {"run_at": "invalid"}, {"run_at": "2001-01-01T01:02"}, {"run_at": "2032-02-01T10:00", "after_minutes": 1},
    {"interval_minutes": 5, "wait_for_idle": True}, {"interval_minutes": 2, "cron": "* * * * *"},
])
def test_invalid_one_off_settings(tmp_path, settings):
    with pytest.raises(ValueError):
        fleet.create_schedule("test", ["a"], path=tmp_path / "schedules.json", **settings)


def test_one_off_uncertain_send_never_replays(tmp_path, monkeypatch):
    path = tmp_path / "schedules.json"
    fleet.create_schedule("test", ["a"], one_off=True, path=path)

    def interrupted(*args, **kwargs):
        raise RuntimeError("interrupted")

    monkeypatch.setattr(fleet, "send_agent_input", interrupted)
    with pytest.raises(RuntimeError):
        fleet.tick_schedules(path=path)
    result, = fleet.tick_schedules(path=path)
    assert "Delivery unconfirmed" in result["error"] and result["schedule"]["finished_at"]


def test_agents_preview_uses_latest_snapshot_without_live_calls(tmp_path, monkeypatch):
    from orchestrator import server

    path = tmp_path / "machines.json"
    monkeypatch.setitem(server.API_FILES, "machines", path)
    monkeypatch.setattr(fleet, "load_schedules", lambda: [{"id": "latest"}])
    monkeypatch.setattr(fleet, "list_agents", lambda **_: pytest.fail("preview must not use SSH"))
    monkeypatch.setattr(fleet, "launch_options", lambda: pytest.fail("preview must not call herdr"))
    assert server.agents_preview()["live"]["agents"] == []
    path.write_text(json.dumps({"collected_at": "2026-12-23T01:00:00+00:00", "machines": [
        {"class": "local", "label": "my-pc", "herdr": {"agents": [{"name": "worker", "pane_id": "p"}]}},
        {"class": "ssh", "label": "server", "herdr": {"agents": [{"name": "other"}]}},
        {"class": "cloud", "label": "cloud", "herdr": {"agents": [{"name": "ignore"}]}}
    ]}), encoding="utf8")
    options = {"machines": ["local", "server"]}
    cache = ({"collected_at": "2026-12-23T00:00:00+00:00", "agents": []}, options)
    preview = server.agents_preview(cache)
    assert [a["machine"] for a in preview["live"]["agents"]] == ["local", "server"]
    assert preview["options"] == options and preview["schedules"] == [{"id": "latest"}]
    cache[0]["collected_at"] = "2026-12-23T02:00:00+00:00"
    assert server.agents_preview(cache)["live"] == cache[0]


def test_agent_sort_uses_session_names_and_keeps_missing_last():
    rows = [{"name": "z", "title": "A"}, {"name": "claude:id", "session": "agent10"},
            {"name": "agent2", "title": "B"}]
    assert fleet.sorted_agents(rows, "name") == [rows[2], rows[1], rows[0]]
    assert fleet.sorted_agents(rows, "title", descending=True) == [rows[2], rows[0], rows[1]]
    assert fleet.sorted_agents(rows, "status") == rows
