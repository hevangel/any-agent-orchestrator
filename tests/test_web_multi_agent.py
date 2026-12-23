import json
import os
import shutil
import subprocess
import threading
import time

import pytest

from orchestrator import (
    cli,
    web,
    web_chatgpt_image,
    web_flow,
    web_flow_music,
    web_gemini_image,
    web_gemini_video,
    web_muse,
)


def test_session_sanitization_and_context(monkeypatch):
    monkeypatch.delenv("AAO_WEB_SESSION", raising=False)
    assert web.current_session() is None
    assert web.active_tab_id() is None

    with web.use_session("agent_1.flow-run"):
        assert web.current_session() == "agent_1.flow-run"
        assert web.active_tab_id() == "aao-tab:agent_1.flow-run"
        assert not web.is_ephemeral_tab()
    assert web.current_session() is None

    monkeypatch.setenv("AAO_WEB_SESSION", "env-worker")
    assert web.current_session() == "env-worker"
    assert web.active_tab_id() == "aao-tab:env-worker"

    with pytest.raises(ValueError):
        web.sanitize_session("bad session/name")


def test_browser_lock_is_fifo_and_reentrant(tmp_path, monkeypatch):
    monkeypatch.setenv("AAO_WEB_LOCK_DIR", str(tmp_path))
    order = []
    t1_ready = threading.Event()
    t1_release = threading.Event()

    def worker1():
        with web.browser_lock("flow", op="w1"):
            # Re-entrant lock in same thread must not deadlock.
            with web.browser_lock("gemini", op="w1-nested"):
                order.append("w1")
                t1_ready.set()
                t1_release.wait(timeout=5)

    def worker(name, delay):
        t1_ready.wait(timeout=5)
        time.sleep(delay)
        with web.browser_lock("gemini", op=name):
            order.append(name)

    threads = [
        threading.Thread(target=worker1),
        threading.Thread(target=worker, args=("w2", 0.02)),
        threading.Thread(target=worker, args=("w3", 0.08)),
    ]
    for t in threads:
        t.start()
    assert t1_ready.wait(timeout=5)
    time.sleep(0.18)
    t1_release.set()
    for t in threads:
        t.join(timeout=5)
    assert order == ["w1", "w2", "w3"]


def test_browser_lock_evicts_dead_pid_and_expired_tickets(tmp_path, monkeypatch):
    monkeypatch.setenv("AAO_WEB_LOCK_DIR", str(tmp_path))
    queue_dir = tmp_path / "gemini"
    queue_dir.mkdir(parents=True)
    # Earlier ticket from a dead PID
    dead = queue_dir / "00000000000000000001-999999-deadbeef.ticket"
    dead.write_text(json.dumps({"pid": 999999, "created_at": time.time(), "ttl_s": 300}), encoding="utf-8")
    # Earlier ticket from current PID that already exceeded TTL
    stale = queue_dir / "00000000000000000002-1-stale001.ticket"
    stale.write_text(json.dumps({"pid": os.getpid(), "created_at": time.time() - 500, "ttl_s": 10}), encoding="utf-8")

    monkeypatch.setattr(web, "_pid_alive", lambda pid: pid == os.getpid())
    with web.browser_lock("flow", op="fresh", wait_timeout_s=5):
        assert not dead.exists()
        assert not stale.exists()


def test_run_script_wraps_tab_and_tracks_target_id(tmp_path, monkeypatch):
    monkeypatch.setenv("AAO_WEB_LOCK_DIR", str(tmp_path))
    seen = {}

    def fake_raw(target, script, timeout_s=180):
        seen["target"] = target
        seen["script"] = script
        return {
            "__aao_tab_envelope__": True,
            "targetId": "CDP-TARGET-42",
            "result": json.dumps({"ok": True, "url": "https://flow.google.com/"}),
        }

    monkeypatch.setattr(web, "_run_raw_script", fake_raw)
    with web.use_session("intel-worker"):
        res = web.run_script("flow", "async page => ({ ok: true })", focus=False)
    assert res == {"ok": True, "url": "https://flow.google.com/"}
    assert '"tabId": "aao-tab:intel-worker"' in seen["script"]
    assert '"focus": false' in seen["script"]
    tabs = web.list_tabs("gemini")["gemini"]
    assert tabs["aao-tab:intel-worker"]["targetId"] == "CDP-TARGET-42"
    assert tabs["aao-tab:intel-worker"]["ephemeral"] is False


def test_close_target_respects_other_agent_tabs_unless_forced(tmp_path, monkeypatch):
    monkeypatch.setenv("AAO_WEB_LOCK_DIR", str(tmp_path))
    monkeypatch.delenv("AAO_WEB_SESSION", raising=False)
    web._write_tabs("gemini", {
        "aao-tab:agent-a": {"targetId": "T1", "ephemeral": False, "pid": os.getpid(), "updated_at": time.time()},
        "aao-tab:agent-b": {"targetId": "T2", "ephemeral": False, "pid": os.getpid(), "updated_at": time.time()},
    })
    monkeypatch.setattr(web, "is_open", lambda target: True)
    closed_browser = []
    closed_tabs = []
    monkeypatch.setattr(web, "_pw", lambda target, *args, **kw: closed_browser.append((target, args)) or (True, "", ""))
    monkeypatch.setattr(web, "_run_raw_script", lambda target, script, timeout_s=30: closed_tabs.append(script) or {"closed": True})

    # Unscoped close refuses to kill Chrome while agent tabs are open.
    ok, _, err = web.close_target("flow")
    assert not ok and "agent-a" in err and "agent-b" in err
    assert not closed_browser

    # Scoped close closes ONLY agent-a's tab and keeps Chrome running for agent-b.
    with web.use_session("agent-a"):
        ok, _, _ = web.close_target("flow")
    assert ok
    assert len(closed_tabs) == 1 and "aao-tab:agent-a" in closed_tabs[0]
    assert not closed_browser
    assert list(web._read_tabs("gemini")) == ["aao-tab:agent-b"]

    # Force close shuts down Chrome and clears remaining tabs.
    ok, _, _ = web.close_target("flow", force=True)
    assert ok and closed_browser == [("flow", ("close",))]
    assert web._read_tabs("gemini") == {}


def test_release_closes_only_ephemeral_tab_and_keeps_chrome_for_other_agents(tmp_path, monkeypatch):
    monkeypatch.setenv("AAO_WEB_LOCK_DIR", str(tmp_path))
    monkeypatch.setenv("AAO_WEB_KEEP_OPEN", "0")
    monkeypatch.delenv("AAO_WEB_SESSION", raising=False)
    web._write_tabs("gemini", {
        "aao-tab:other": {"targetId": "T-OTHER", "ephemeral": False, "pid": os.getpid(), "updated_at": time.time()},
    })
    monkeypatch.setattr(web, "is_open", lambda target: True)
    pw_calls = []
    monkeypatch.setattr(web, "_pw", lambda target, *args, **kw: pw_calls.append(args) or (True, "", ""))
    monkeypatch.setattr(web, "_run_raw_script", lambda target, script, timeout_s=30: {"closed": True})

    ok, _, _ = web.open_target("flow")
    assert ok and web.is_ephemeral_tab()
    web.release("flow")
    assert web.active_tab_id() is None
    assert pw_calls == []  # did NOT call playwright-cli close while "other" is still tracked


def test_flow_generate_splits_submit_poll_and_download(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "open_target", lambda target, **kw: (True, "reused", ""))
    monkeypatch.setattr(web, "release", lambda target, **kw: None)
    monkeypatch.setattr(web_flow.time, "sleep", lambda _: None)
    calls = []

    def fake_run(op, timeout_s=180, *, focus=True, **args):
        calls.append((op, focus))
        if op == "generate-prepare":
            return {"ok": True, "url": "https://flow.google.com/project/p1"}
        if op == "generate-reference-upload":
            return {"ok": True}
        if op == "generate-start":
            return {"ok": True, "before": [], "url": "https://flow.google.com/project/p1"}
        if op == "generate-poll":
            done = sum(1 for c, _ in calls if c == "generate-poll") >= 2
            return {"ok": True, "done": done, "found": 1 if done else 0,
                    "generated": [{"index": 1, "type": "video", "name": "clip"}] if done else []}
        if op == "generate-download":
            return {"ok": True, "path": str(tmp_path / "clip.mp4"), "files": [str(tmp_path / "clip.mp4")]}
        raise AssertionError(op)

    ref = tmp_path / "ref.png"
    ref.write_bytes(b"png")
    monkeypatch.setattr(web_flow, "run", fake_run)
    result = web_flow.generate("video", "prompt", tmp_path, project="p1", references=(ref,))
    assert result["ok"] is True
    assert calls == [
        ("generate-prepare", True),
        ("generate-reference-upload", True),
        ("generate-start", True),
        ("generate-poll", False),
        ("generate-poll", False),
        ("generate-download", True),
    ]


def test_gemini_image_splits_submit_poll_and_download(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "open_target", lambda target, **kw: (True, "reused", ""))
    monkeypatch.setattr(web, "release", lambda target, **kw: None)
    monkeypatch.setattr(web_gemini_image.time, "sleep", lambda _: None)
    calls = []

    def fake_script(target, script, timeout_s=180, *, focus=True, **kw):
        calls.append((target, focus))
        if len(calls) == 1:
            return {"ok": True, "sent": True, "previous": 0, "url": "https://gemini.google.com/app/1234567890abcdef"}
        if len(calls) == 2:
            return {"ok": True, "ready": False, "busy": True}
        if len(calls) == 3:
            return {"ok": True, "ready": True}
        return {"ok": True, "path": str(tmp_path / "out.png"), "url": "https://gemini.google.com/app/1234567890abcdef"}

    monkeypatch.setattr(web, "run_script", fake_script)
    res = web_gemini_image.generate("a blue empress", tmp_path)
    assert res["ok"] is True
    assert calls == [("gemini", True), ("gemini", False), ("gemini", False), ("gemini", True)]


def test_cli_session_flag_and_web_tabs(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AAO_WEB_LOCK_DIR", str(tmp_path))
    web._write_tabs("gemini", {
        "aao-tab:worker-1": {"targetId": "T1", "ephemeral": False, "pid": os.getpid(), "updated_at": time.time()},
    })
    monkeypatch.setattr(web, "open_sessions", lambda: {"aao-web-gemini"})
    rc = cli.main(["web", "tabs", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert "aao-web-gemini" in data["open_browsers"]
    assert "aao-tab:worker-1" in data["tabs"]["gemini"]


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_all_refactored_js_scripts_are_valid(tmp_path):
    scripts = {
        "tab_wrapper.js": web._wrap_tab_script("async page => ({ ok: true })", "aao-tab:test", "T1", True),
        "close_tab.js": web.CLOSE_TAB_SCRIPT.replace("__TAB_CFG__", "{}"),
        "page_poll.js": web.PAGE_POLL_SCRIPT.replace("__CFG__", "{}"),
        "flow.js": web_flow.SCRIPT.replace("__CFG__", "{}"),
        "gemini_img_submit.js": web_gemini_image.SUBMIT_SCRIPT.replace("__CFG__", "{}"),
        "gemini_img_poll.js": web_gemini_image.POLL_SCRIPT.replace("__CFG__", "{}"),
        "gemini_img_dl.js": web_gemini_image.DOWNLOAD_SCRIPT.replace("__CFG__", "{}"),
        "gemini_vid_submit.js": web_gemini_video.SUBMIT_SCRIPT.replace("__CFG__", "{}"),
        "gemini_vid_poll.js": web_gemini_video.POLL_SCRIPT.replace("__CFG__", "{}"),
        "gemini_vid_dl.js": web_gemini_video.DOWNLOAD_SCRIPT.replace("__CFG__", "{}"),
        "chatgpt_img_submit.js": web_chatgpt_image.SUBMIT_SCRIPT.replace("__CFG__", "{}"),
        "chatgpt_img_poll.js": web_chatgpt_image.POLL_SCRIPT.replace("__CFG__", "{}"),
        "chatgpt_img_dl.js": web_chatgpt_image.DOWNLOAD_SCRIPT.replace("__CFG__", "{}"),
        "flow_music_submit.js": web_flow_music.SUBMIT_SCRIPT.replace("__CFG__", "{}"),
        "flow_music_poll.js": web_flow_music.POLL_SCRIPT.replace("__CFG__", "{}"),
        "flow_music_dl.js": web_flow_music.DOWNLOAD_SCRIPT.replace("__CFG__", "{}"),
        "muse_submit.js": web_muse.SUBMIT_SCRIPT.replace("__CFG__", "{}"),
        "muse_poll.js": web_muse.POLL_SCRIPT.replace("__CFG__", "{}"),
        "muse_dl.js": web_muse.DOWNLOAD_SCRIPT.replace("__CFG__", "{}"),
    }
    for name, body in scripts.items():
        path = tmp_path / name
        path.write_text("const f = " + body, encoding="utf-8")
        done = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
        assert done.returncode == 0, f"{name}: {done.stderr}"


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_tab_wrapper_isolates_two_agents_and_skips_focus_on_poll(tmp_path):
    script_a = web._wrap_tab_script("async p => ({ tab: p._id, url: p.url() })", "aao-tab:alpha", None, True)
    script_b = web._wrap_tab_script("async p => ({ tab: p._id, url: p.url() })", "aao-tab:beta", None, True)
    poll_a = web._wrap_tab_script("async p => ({ tab: p._id })", "aao-tab:alpha", "TID-2", False)
    fixture = tmp_path / "tab_isolation.js"
    fixture.write_text(
        f"""
        const runA = {script_a};
        const runB = {script_b};
        const pollA = {poll_a};
        let nextId = 1;
        const makePage = (url = 'about:blank') => {{
          const id = nextId++;
          const p = {{
            _id: id,
            _name: '',
            _closed: false,
            _focused: 0,
            _targetId: 'TID-' + id,
            url: () => url,
            isClosed: () => p._closed,
            bringToFront: async () => {{ p._focused++; }},
            evaluate: async (fn, arg) => {{
              const src = String(fn);
              if (src.includes('window.name =')) {{ p._name = arg; return; }}
              if (src.includes('window.name')) return p._name;
              return null;
            }},
          }};
          return p;
        }};
        const pages = [makePage('https://root')];
        const ctx = {{
          pages: () => pages,
          newPage: async () => {{ const p = makePage(); pages.push(p); return p; }},
          newCDPSession: async p => ({{
            send: async () => ({{ targetInfo: {{ targetId: p._targetId }} }}),
            detach: async () => {{}},
          }}),
        }};
        pages[0].context = () => ctx;
        (async () => {{
          const a = JSON.parse(await runA(pages[0]));
          const b = JSON.parse(await runB(pages[0]));
          const focusBefore = pages[1]._focused;
          const p = JSON.parse(await pollA(pages[0]));
          console.log(JSON.stringify({{ a, b, p, focusBefore, focusAfter: pages[1]._focused, count: pages.length }}));
        }})();
        """,
        encoding="utf-8",
    )
    done = subprocess.run(["node", str(fixture)], capture_output=True, text=True, check=True)
    out = json.loads(done.stdout.strip())
    assert out["a"]["result"]["tab"] == 2
    assert out["b"]["result"]["tab"] == 3
    assert out["p"]["result"]["tab"] == 2
    assert out["focusBefore"] == out["focusAfter"]  # poll did NOT steal focus
    assert out["count"] == 3


def test_web_ask_returns_as_soon_as_a_task_asks_in_a_card(monkeypatch):
    card = {"kind": "card", "blocking": True, "text": "Which?", "choices": ["A"]}
    replies = [{"loggedIn": True, "ok": True, "sent": True, "url": "u", "repliesBefore": 0},
               {"loggedIn": True, "ok": True, "done": True, "url": "u", "needsAttention": True, "reply": "", "question": card}]
    scripts = []
    monkeypatch.setattr(web, "run_script", lambda target, script, *a, **kw: scripts.append(script) or replies.pop(0))
    monkeypatch.setattr(web.time, "sleep", lambda s: None)
    out = web._run_page("gemini", "hello", timeout_s=30)
    assert out["question"] == card and out["needsAttention"] and "done" not in out
    assert '"card": "remy-elicitation-card"' in scripts[1]
