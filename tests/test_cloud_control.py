import pytest

from orchestrator import cloud_control, drivers, fleet, web_antigravity, web_code, web_codex

KEY = "12345678-1234-1234-1234-123456789abc"


def test_cloud_row():
    row, = cloud_control.rows({"providers": [{"provider": "claude", "tasks": [
        {"title": "Review", "id": "session_123", "repo": "org/src", "state": "running", "url": "https://claude.ai/code/session_123"}]}]})
    assert (row["machine"], row["agent"], row["name"], row["session"], row["cwd"], row["title"]) == (
        "cloud", "claude", "claude:session_123", "Review", "org/src", "")


@pytest.mark.parametrize("agent", ["kiro", "claude", "codex", "antigravity"])
def test_cloud_launch_and_schedule(agent, monkeypatch, tmp_path):
    calls = []

    def record(*args, **kwargs):
        calls.append((args, kwargs))
        return {"ok": True, "id": KEY}

    for module in (web_code, web_codex):
        monkeypatch.setattr(module, "session", record)
    monkeypatch.setattr(web_antigravity, "ask", record)

    def herdr(machine, *args, **kwargs):
        calls.append((args, kwargs))
        return True, {"result": {"workspace": {"workspace_id": "w"}, "root_pane": {"pane_id": "p"}}}, None

    def start(cli, machine, pane, args, **kwargs):
        calls.append((args, kwargs))
        return "active", None, "", []

    monkeypatch.setattr(drivers, "_herdr", herdr)
    monkeypatch.setattr(drivers, "start_interactive", start)
    monkeypatch.setattr(fleet, "_live_named_agent", lambda name: {"name": name})
    result = fleet.launch_agent(agent, machine="cloud", prompt="start task")
    assert result["machine"] == "cloud"
    assert "start task" in str(calls)
    if agent == "codex":
        assert calls[-1][1]["workIn"] == "Cloud"
    if agent in ("kiro", "claude"):
        assert "--cloud" in calls[1][0]
    calls.clear()
    key = "session_123" if agent == "claude" else KEY
    path = tmp_path / "schedules.json"
    schedule = fleet.create_schedule("continue task", [f"cloud:{agent}:{key}"], interval_minutes=5, path=path)
    fleet.run_schedule_now(schedule["id"], path=path)
    assert len(calls) == 1 and "continue task" in str(calls)
    assert (key if agent != "kiro" else KEY[-8:]) in str(calls)


def test_cloud_idle_skips_unknown(monkeypatch, tmp_path):
    monkeypatch.setattr(cloud_control, "idle_state", lambda target: "unknown")
    monkeypatch.setattr(fleet.machines, "cloud_kiro", lambda: ([], None))
    monkeypatch.setattr(fleet, "send_agent_input", lambda *a, **kw: pytest.fail("should skip"))
    entry = fleet.create_schedule("test", ["cloud:claude:session_123"], interval_minutes=2,
                                  only_when_idle=True, path=tmp_path / "test.json")
    fleet._execute_schedule(entry)
    assert entry["last_status"] == "skipped (busy)"


def test_cloud_kill_never_closes_workspace(monkeypatch):
    calls = []
    monkeypatch.setattr(fleet, "_live_named_agent", lambda name: {"name": name})
    monkeypatch.setattr(drivers, "_herdr", lambda machine, *args, **kw: calls.append(args) or (True, {}, None))
    fleet.stop_agent("claude:session_123", machine="cloud", kill=True, workspace_id="shared")
    assert len(calls) == 1 and calls[0][:2] == ("agent", "kill")
