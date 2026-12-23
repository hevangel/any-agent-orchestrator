"""Provider errors may include limit and reset details. Ordinary text is not evidence."""

from orchestrator import cloud_limits, machines, web


def test_structured_cloud_errors():
    kiro = machines.normalize_kiro({"sessions": [
        {"executionTarget": "cloud-sandbox", "sessionId": "a", "status": "failed",
         "error": {"code": "QUOTA_EXCEEDED", "resetAt": "2026-12-24T00:00Z"}},
        {"executionTarget": "cloud-sandbox", "sessionId": "b", "status": "idle",
         "title": "Usage limit reached"}]})
    assert kiro[0]["state"] == "quota exceeded"
    assert kiro[0]["limit_reset"] == "Resets 2026-12-24T00:00Z"
    assert kiro[1]["state"] == "idle"
    codex = machines.normalize_codex([{"status": {"state": "failed", "message": "Rate limit exceeded"}}])
    assert codex[0]["state"] == "rate limit exceeded"


def test_detail_pass_only_updates_failed_claude_sessions(monkeypatch):
    tasks = [{"id": "session_a", "state": "something went wrong"},
             {"id": "session_b", "state": "unread response"},
             {"id": "session_c", "state": "failed"}]
    monkeypatch.setattr(web, "open_target", lambda target: (True, None, None))
    monkeypatch.setattr(web, "release", lambda target: None)

    def scan(target, script, **kwargs):
        assert "https://claude.ai/code/session_a" in script and "session_b" in script
        return {"repos": {"session_b": "acme/repo"}, "errors": {"session_b": "Weekly limit reached", "session_a": "5-hour limit reached\nResets at 3:45 PM",
                           "session_c": "Could not connect"}}

    monkeypatch.setattr(web, "run_script", scan)
    cloud_limits.inspect_sessions("claude", tasks)
    assert [t["state"] for t in tasks] == ["5-hour limit reached", "unread response", "failed"]
    assert tasks[1]["repo"] == "acme/repo"
    assert tasks[0]["limit_reset"] == "Resets at 3:45 PM"


def test_reset_confirmed_without_guessed_time():
    task = {"state": "failed"}
    cloud_limits.apply_limit(task, {"error": "5-hour limit reached\nYour limit has reset. Try again to continue."})
    assert task == {"state": "5-hour limit reached", "limit_reset": "Limit reset - retry available"}
