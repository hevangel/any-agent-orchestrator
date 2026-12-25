from orchestrator import free_tokens, machines, probe, quotas
from orchestrator.state import DATA_DIR, read_json


def test_probe_parsers():
    total, available = probe.parse_meminfo("MemTotal: 1000 kB\nMemFree: 100 kB\nMemAvailable: 400 kB\n")
    assert (total, available) == (1024000, 409600)
    first = probe.parse_proc_stat("cpu  100 0 100 800 0 0 0 0\n")
    second = probe.parse_proc_stat("cpu  150 0 150 900 0 0 0 0\n")
    assert probe.cpu_percent_from_samples(first, second) == 50.0


def test_gpu_parsers():
    smi = ("0, NVIDIA GeForce RTX 3060 Ti, 14, 8192, 4152, 46, 21.68, 610.88\n"
           "1, NVIDIA A100, [N/A], 40960, 0, [N/A], [Not Supported], 610.88\n")
    first, second = probe.parse_nvidia_smi(smi)
    assert first["name"] == "NVIDIA GeForce RTX 3060 Ti" and first["util_percent"] == 14
    assert first["memory_total"] == 8192 * 2**20 and first["memory_used"] == 4152 * 2**20 and first["power_w"] == 21.68
    assert second["index"] == 1 and second["util_percent"] is None and second["power_w"] is None
    lspci = ('00:02.0 "VGA compatible controller" "Intel Corporation" "Alder Lake-N [Intel Graphics]" -p00 "Intel" "Device 7270"\n'
             '00:14.0 "USB controller" "Intel Corporation" "Alder Lake-N xHCI" -p30 "Intel" "Device 7270"\n')
    assert probe.parse_lspci(lspci) == {"00:02.0": "Intel Corporation Alder Lake-N [Intel Graphics]"}


def test_probe_collects_locally():
    doc = probe.collect()
    assert doc["schema"] == "host-v1" and doc["memory"]["total"] and doc["disks"]


def test_herdr_agent_summary():
    payload = {"result": {"agents": [{"agent": "opencode", "agent_status": "idle", "cwd": "/r", "pane_id": "w1:p1"},
                                     {"agent": "claude", "agent_status": "working"}]}}
    summary = machines.summarize_herdr_agents(payload)
    assert summary["counts"] == {"idle": 1, "working": 1}
    assert summary["agents"][0]["pane_id"] == "w1:p1"


def test_cloud_normalizers():
    assert set(machines.CLOUD_PROVIDERS) == {"codex", "claude", "kiro", "antigravity"}
    codex = machines.normalize_codex({"tasks": [{"id": "c1", "title": "T", "status": {"state": "ready"}}]})
    assert codex[0]["state"] == "ready"
    # kiro-cli chat --list-sessions --format json: local sessions per cwd, cloud ones account-wide
    kiro = machines.normalize_kiro([
        {"cwd": "C:\\x", "sessions": [{"sessionId": "l1", "title": "local", "executionTarget": "local", "status": "idle"}]},
        {"cwd": "", "sessions": [
            {"sessionId": "k1", "title": "Older", "updatedAt": "2026-11-29T23:12:41Z", "executionTarget": "cloud-sandbox", "status": "idle"},
            {"sessionId": "k2", "title": "Newer", "updatedAt": "2026-11-30T04:44:17Z", "executionTarget": "cloud-sandbox", "status": "running"}]}])
    assert [t["id"] for t in kiro] == ["k2", "k1"] and kiro[0]["state"] == "running"
    assert kiro[0]["url"] == "https://app.kiro.dev/session/k2"
    claude = machines.normalize_claude_web({"sections": [
        {"items": [{"id": "s1", "type": "code", "title": "Fix", "status": "Merged", "runs_on": "cloud",
                    "url": "https://claude.ai/code/s1"}]},
        {"items": [{"id": "s1", "type": "code", "title": "Fix", "runs_on": "cloud"},
                   {"id": "s2", "type": "code", "title": "Mine", "runs_on": "machine"},
                   {"id": "c3", "type": "chat", "title": "Chat"}]}]})
    assert [(t["id"], t["state"], t["url"]) for t in claude] == [("s1", "merged", "https://claude.ai/code/s1")]


def test_claude_cloud_reads_the_cached_web_listing(tmp_path, monkeypatch):
    import orchestrator.state as state
    monkeypatch.setattr(state, "STATE_DIR", tmp_path)
    tasks, error = machines.cloud_claude()
    assert tasks == [] and "cannot list" in error
    (tmp_path / machines.CLAUDE_CLOUD_FILE).write_text('{"tasks": [{"id": "s1", "state": "idle"}]}', encoding="utf-8")
    assert machines.cloud_claude() == ([{"id": "s1", "state": "idle"}], None)


def test_codex_web_keeps_cloud_threads():
    tasks = machines.normalize_codex_web({"ok": True, "threads": [
        {"id": "t1", "title": "Slopman-e", "runsOn": "cloud", "active": False, "url": "https://chatgpt.com/local/t1"},
        {"id": "t2", "title": "Busy", "runsOn": "cloud", "active": True, "url": "https://chatgpt.com/local/t2"},
        {"id": "t3", "title": "Remote", "runsOn": "remote", "url": "https://chatgpt.com/local/t3"}]})
    assert [(t["id"], t["state"], t["provider"]) for t in tasks] == [("t1", "idle", "codex"), ("t2", "active", "codex")]


def test_codex_cloud_merges_cli_tasks_and_cached_threads(tmp_path, monkeypatch):
    import orchestrator.state as state
    monkeypatch.setattr(state, "STATE_DIR", tmp_path)
    # codex cloud list returns no tasks for the new cloud threads
    monkeypatch.setattr(machines, "_run", lambda *a, **k: (True, '{"tasks": [], "cursor": null}', ""))
    assert machines.cloud_codex() == ([], None)
    res = machines.refresh_codex_cloud({"ok": True, "threads": [{"id": "t1", "title": "Slopman-e", "runsOn": "cloud"}]})
    assert res["ok"] and len(res["tasks"]) == 1
    tasks, error = machines.cloud_codex()
    assert error is None and [t["title"] for t in tasks] == ["Slopman-e"]
    # a failed web read leaves the cache alone; a failed CLI still shows the cached threads
    assert machines.refresh_codex_cloud({"ok": False, "reason": "login page"}) == {"ok": False, "error": "login page"}
    monkeypatch.setattr(machines, "_run", lambda *a, **k: (False, "", "codex: not found"))
    assert not machines.refresh_codex_cloud({"ok": True, "threads": []})["ok"]
    assert [t["id"] for t in machines.cloud_codex()[0]] == ["t1"]


def test_quota_cli_normalizer():
    qcli = quotas.from_quota_cli([{"provider": "Antigravity", "accountLabel": "me",
                                   "windows": [{"label": "5h", "remainingPercent": 80, "resetAt": 1800000000}]}])
    assert qcli[0]["provider"] == "agy"
    assert qcli[0]["windows"][0]["used_pct"] == 20 and qcli[0]["windows"][0]["seconds"] == 18000


def test_runout_projection():
    assert quotas.project([(0, 10), (3600, 20)], None, "5-hour", None, 3600) == 8 * 3600
    assert quotas.project([(0, 10)], None, "5-hour", None, 0) is None


def test_free_tokens_validation():
    assert free_tokens.validate(read_json(DATA_DIR / "free_tokens.json")) == []
    bad = {"schema": "free-tokens-v1", "updated_at": "2026-11-11", "sources": [
        {"id": "x", "provider": "p", "offer": "o", "kind": "nope", "amount": "1", "access": ["cli"],
         "url": "http://insecure", "verified_at": "11/11/2026", "status": "active"}]}
    errors = free_tokens.validate(bad)
    assert any("kind" in e for e in errors) and any("https" in e for e in errors) and any("YYYY" in e for e in errors)


def test_env_hosts_join_herdr_machines_once(monkeypatch):
    monkeypatch.setattr(machines, "herdr_machines", lambda: (
        [{"label": "oc1.hevangel.com", "target": "oc1.hevangel.com"}], None))
    monkeypatch.setattr(machines, "env_machines", lambda: [
        {"id": "env:oc1", "label": "oc1", "target": "oc1.hevangel.com", "herdr_label": "oc1.hevangel.com"},
        {"id": "env:serv00", "label": "serv00", "target": "serv00", "herdr_label": None}])
    found, error = machines.ssh_machines()
    assert error is None
    by_label = {m["label"]: m for m in found}
    assert set(by_label) == {"oc1.hevangel.com", "serv00"}
    assert by_label["oc1.hevangel.com"]["herdr_supported"] is True
    assert by_label["serv00"]["herdr_supported"] is False


def test_collect_ssh_reads_herdr_only_when_supported(monkeypatch):
    asked = []
    monkeypatch.setattr(machines, "_run", lambda args, **kw: (True, '{"os": "freebsd"}', ""))
    monkeypatch.setattr(machines, "herdr_agents",
                        lambda label=None: asked.append(label) or {"counts": {}, "agents": []})
    no_herdr = machines.collect_ssh({"label": "serv00", "target": "serv00", "herdr_supported": False})
    assert no_herdr["herdr_supported"] is False and asked == []
    with_herdr = machines.collect_ssh({"label": "oc1", "target": "oc1.hevangel.com",
                                       "herdr_label": "oc1.hevangel.com", "herdr_supported": True})
    assert with_herdr["herdr_supported"] is True and asked == ["oc1.hevangel.com"]


def test_claude_status_before_environment():
    from orchestrator import web_code

    for status in ("Something went wrong", "Unread response"):
        assert web_code.where({"detail": status + " · Cloud · Merged"})["runs_on"] == "cloud"

def test_antigravity_cloud_only_and_failed_read_retains_cache(monkeypatch, tmp_path):
    from orchestrator import state, web_antigravity, web_questions
    monkeypatch.setattr(machines.cloud_limits, "inspect_sessions", lambda *_: None)
    monkeypatch.setattr(web_questions, "cache_provider", lambda *_: 0)

    monkeypatch.setattr(state, "STATE_DIR", tmp_path)
    key = "12345678-1234-1234-1234-123456789abc"
    row = {"id": key, "title": "Cloud", "state": "running"}
    monkeypatch.setattr(web_antigravity, "sessions", lambda: {
        "ok": True, "rows": [row, row, {"id": "rc~machine~" + key}]})
    assert machines.refresh_antigravity_cloud()["ok"]
    monkeypatch.setattr(web_antigravity, "sessions", lambda: {"ok": False, "error": "offline"})
    assert not machines.refresh_antigravity_cloud()["ok"]
    tasks, error = machines.cloud_antigravity()
    assert not error and [t["id"] for t in tasks] == [key]
    assert tasks[0]["state"] == "running"
    assert tasks[0]["url"] == "https://antigravity.google.com/remote/c/" + key


def test_cloud_log_cache_and_fallback(monkeypatch, tmp_path):
    from orchestrator import state, web_questions

    monkeypatch.setattr(state, "STATE_DIR", tmp_path)
    monkeypatch.setattr(web_questions.web, "background_script",
                        lambda *a, **k: {"ok": True, "text": "hello transcript", "questions": [{"prompt": "Q"}]})
    live = web_questions.read("antigravity:12345678-1234-1234-1234-123456789abc")
    assert live["ok"] and live["text"] == "hello transcript" and live["read_at"]

    # If a later live read fails, return the cached transcript with questions cleared.
    monkeypatch.setattr(web_questions.web, "background_script",
                        lambda *a, **k: {"ok": False, "error": "offline"})
    fallback = web_questions.read("antigravity:12345678-1234-1234-1234-123456789abc")
    assert fallback["ok"] and fallback["cached"] and fallback["text"] == "hello transcript"
    assert fallback["questions"] == [] and fallback["error"] == "offline"
