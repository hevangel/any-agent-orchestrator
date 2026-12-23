import json

import pytest

from orchestrator import web_antigravity as antigravity


CHAT = "4b7de765-9d2e-42ad-a901-09ccf221bfc3"
BASE = "https://antigravity.google.com/remote"


@pytest.mark.parametrize("reference, path", [
    (None, "?project=outside-of-project"),
    (CHAT, f"/{CHAT}"),
    (f"{BASE}/c/{CHAT}?project=example", f"/c/{CHAT}"),
])
def test_cloud_conversation_urls(reference, path):
    assert antigravity._conversation_url(reference) == BASE + path


@pytest.mark.parametrize("reference", [f"{BASE}/c/rc~{CHAT}", f"https://example.com/{CHAT}"])
def test_rejects_connected_and_foreign_conversations(reference):
    with pytest.raises(ValueError, match="cloud conversation"):
        antigravity.ask("hello", chat=reference)


def test_ask_submits_once_and_waits_in_background(monkeypatch):
    url = f"{BASE}/{CHAT}"
    scripts = []
    states = iter([
        {"ok": True, "url": url, "repliesBefore": 3},
        {"ok": True, "url": url, "busy": True, "reply": "partial"},
        {"ok": True, "url": url, "busy": False, "reply": "done"},
        {"ok": True, "url": url, "busy": False, "reply": "done"},
    ])

    def run_script(target, script, **kwargs):
        scripts.append((target, json.loads(script.split("const cfg = ", 1)[1].split(";\n", 1)[0]), kwargs))
        return next(states)

    released = []
    monkeypatch.setattr(antigravity.web, "open_target", lambda *a, **kw: (True, "", ""))
    monkeypatch.setattr(antigravity.web, "run_script", run_script)
    monkeypatch.setattr(antigravity.web, "release", lambda target, **kw: released.append(target))
    monkeypatch.setattr(antigravity.time, "sleep", lambda seconds: None)

    assert antigravity.ask("hello", expect="^done$", chat=CHAT) == {
        "target": "antigravity", "ok": True, "url": url, "reply": "done",
    }
    assert scripts[0][1] == {"chat": CHAT, "url": url, "prompt": "hello"}
    assert all(cfg == {"chat": CHAT, "prompt": "hello", "repliesBefore": 3} and options["focus"] is False
               for _, cfg, options in scripts[1:])
    assert released == ["antigravity"]
