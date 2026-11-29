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

    nxt = fleet.next_cron_time("30 9 * * 1-5", datetime(2026, 11, 29, 8, 0, tzinfo=timezone.utc))
    # 2026-11-29 is Sunday -> next Mon is 2026-11-30 09:30 UTC
    assert nxt == datetime(2026, 11, 30, 9, 30, tzinfo=timezone.utc)

    with pytest.raises(ValueError):
        fleet.next_cron_time("bad cron")

    entry = fleet.create_schedule(name="Hourly", agent="claude", interval_minutes=60, prompt="Check queue")
    assert entry["enabled"] is True
    assert len(fleet.load_schedules()) == 1

    paused = fleet.set_schedule_enabled(entry["id"], False)
    assert paused["enabled"] is False
    assert fleet.tick_schedules(now=datetime.now(timezone.utc) + timedelta(hours=2)) == []

    resumed = fleet.set_schedule_enabled(entry["id"], True)
    assert resumed["enabled"] is True

    monkeypatch.setattr(fleet, "launch_agent", lambda **kw: {"ok": True, "agent_name": "aao-run-1"})
    ran = fleet.tick_schedules(now=datetime.now(timezone.utc) + timedelta(hours=2))
    assert len(ran) == 1
    assert ran[0]["ok"] is True
    assert fleet.load_schedules()[0]["run_count"] == 1
    assert fleet.load_schedules()[0]["last_agent_name"] == "aao-run-1"

    assert fleet.delete_schedule(entry["id"]) is True
    assert fleet.load_schedules() == []


def test_cli_agents_and_schedules_and_tui_machines(tmp_path, monkeypatch, capsys):
    sched_file = tmp_path / "schedules.json"
    monkeypatch.setattr(fleet, "SCHEDULES_FILE", sched_file)
    monkeypatch.setattr(fleet, "list_agents", lambda machine=None: {"agents": [{"machine": "local", "name": "a1", "agent": "claude", "status": "idle", "cwd": "B:\\x", "title": "t"}], "errors": {}})

    assert cli.main(["agents", "list", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["agents"][0]["name"] == "a1"

    assert cli.main(["schedules", "add", "--name", "Nightly", "--agent", "codex", "--every", "120", "--json"]) == 0
    created = json.loads(capsys.readouterr().out)["schedule"]
    assert cli.main(["schedules", "pause", created["id"]]) == 0
    capsys.readouterr()
    assert cli.main(["schedules", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)["schedules"]
    assert listed[0]["enabled"] is False

    agents_renderables = tui.render_agents_renderables(live_agents=fleet.list_agents(), schedules=listed)
    assert len(agents_renderables) == 3
    machines_renderables = tui.render_machines_renderables({"missing": True})
    assert len(machines_renderables) == 1


def test_server_collector_and_schedule_intervals():
    from orchestrator import server
    assert server.INTERVALS == {"machines": 60, "quotas": 900, "usage": 3600}
    assert server.SCHEDULE_TICK_SECONDS == 60.0


def test_cloud_provider_order_places_claude_before_cursor(monkeypatch):
    monkeypatch.setattr(machines, "cloud_codex", lambda: ([], None))
    monkeypatch.setattr(machines, "cloud_copilot", lambda: ([], None))
    monkeypatch.setattr(machines, "cloud_cursor", lambda: ([], None))
    monkeypatch.setitem(machines.CLOUD_PROVIDERS, "codex", ("Codex cloud", machines.cloud_codex, "codex"))
    monkeypatch.setitem(machines.CLOUD_PROVIDERS, "copilot", ("Copilot coding agent", machines.cloud_copilot, "copilot"))
    monkeypatch.setitem(machines.CLOUD_PROVIDERS, "cursor", ("Cursor cloud agents", machines.cloud_cursor, "cursor"))
    ids = [m["provider"] for m in machines.collect_cloud()]
    assert ids.index("claude") < ids.index("cursor")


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
