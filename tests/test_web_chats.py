import json

import pytest

from orchestrator import cli, web_chats


def test_resolve_ids_and_urls_without_a_browser():
    chat = "E41373EF-1da1-49bb-8d9c-9157a12e7137"
    want = {"id": chat.lower(), "url": f"https://claude.ai/chat/{chat.lower()}"}
    assert web_chats.resolve("claude", chat) == want
    assert web_chats.resolve("claude", f"https://claude.ai/chat/{chat}?x=1") == want


def test_unstudied_target_is_refused():
    with pytest.raises(ValueError):
        web_chats.resolve("zai", "some title")


def test_script_payload_is_valid_json(monkeypatch):
    seen = {}
    monkeypatch.setattr(web_chats.web, "run_script", lambda target, script, timeout: seen.update(script=script) or {"ok": True})
    web_chats.run("claude", "move", chat='a "quoted" title', group="G", create=True)
    cfg = json.loads(seen["script"].split("const cfg = ", 1)[1].split(", r = cfg.recipe;", 1)[0])
    assert cfg["op"] == "move" and cfg["chat"] == 'a "quoted" title' and cfg["recipe"]["pin"] == "Pin"


def test_delete_group_needs_yes(capsys):
    assert cli.main(["chats", "claude", "delete-group", "G"]) == 1
    assert "--yes" in capsys.readouterr().out


def test_session_ids_resolve_without_a_browser():
    out = web_chats.resolve("claude-code-web", "https://claude.ai/code/session_01B3Vkm9gxDmezuT1LfBMCE7?x=1")
    assert out == {"id": "session_01B3Vkm9gxDmezuT1LfBMCE7", "url": "https://claude.ai/code/session_01B3Vkm9gxDmezuT1LfBMCE7"}


@pytest.mark.parametrize("item, want", [
    ({"detail": "Cloud · Merged · 2 pull requests", "env": "cloud"}, ("cloud", None, None)),
    ({"detail": "sidonia · Connected", "env": "bridge"}, ("machine", "sidonia", "Connected")),
    ({"detail": "Remote Control · Offline", "env": "bridge"}, ("machine", None, "Offline")),
    ({"detail": "Cloud"}, ("cloud", None, None)),
    ({}, (None, None, None)),
])
def test_where_a_session_runs(item, want):
    from orchestrator import web_code

    got = web_code.where(item)
    assert (got["runs_on"], got["machine"], got["connection"]) == want


def test_where_label():
    from orchestrator import web_code

    assert web_code.where_label({"runs_on": "machine", "machine": None, "connection": "Offline"}) == "unnamed machine (offline)"
    assert web_code.where_label({"runs_on": "cloud"}) == "cloud"


def test_section_names_are_aliases(monkeypatch):
    seen = {}
    monkeypatch.setattr(web_chats, "session", lambda target, op, **kw: seen.update(op=op, kw=kw) or {"ok": True, "sections": []})
    assert cli.main(["chats", "claude-code-web", "sections"]) == 0
    assert seen["op"] == "list"
    assert cli.main(["chats", "claude", "new-section", "X"]) == 0
    assert seen == {"op": "new-group", "kw": {"group": "X", "chat": None}}


def test_open_sessions_and_shared_login(monkeypatch):
    from orchestrator import web

    listing = ("### Browsers\n- aao-web-claude:\n  - status: open\n  - browser-type: chrome\n"
               "- aao-web-grok:\n  - status: closed\n")
    monkeypatch.setattr(web, "_run", lambda argv, timeout=0: (True, listing, ""))
    assert web.open_sessions() == {"aao-web-claude"}
    assert web.login_name("claude-code-web") == "claude"
    assert web.is_open("claude-code-web") and not web.is_open("grok")


def test_chatgpt_ids_resolve_from_project_urls():
    chat = "6af5514c-4acc-83e8-95f3-bb41ffce89c4"
    want = {"id": chat, "url": f"https://chatgpt.com/c/{chat}"}
    assert web_chats.resolve("chatgpt", f"https://chatgpt.com/g/g-p-6af5537d6ecc8191a4adfe0883017599-ai/c/{chat}") == want
    assert web_chats.resolve("chatgpt", chat.upper()) == want


def test_chatgpt_uses_its_own_script(monkeypatch):
    seen = {}
    monkeypatch.setattr(web_chats.web, "run_script", lambda target, script, timeout: seen.update(script=script) or {"ok": True})
    web_chats.run("chatgpt", "move", chat="Calculate Sum", group="P", create=True)
    cfg = json.loads(seen["script"].split("const cfg = ", 1)[1].split(", r = cfg.recipe;", 1)[0])
    assert cfg["recipe"]["engine"] == "chatgpt" and cfg["group"] == "P"
    assert "projectChats" in seen["script"] and "__CFG__" not in seen["script"]


def test_project_names_are_aliases(monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(web_chats, "session", lambda target, op, **kw: seen.update(op=op, kw=kw) or {"ok": True, "sections": []})
    assert cli.main(["chats", "chatgpt", "projects"]) == 0 and seen["op"] == "list"
    assert cli.main(["chats", "chatgpt", "list", "--project", "AI"]) == 0 and seen["kw"] == {"group": "AI", "status": None}
    assert cli.main(["chats", "chatgpt", "unproject", "X"]) == 0 and seen["op"] == "ungroup"
    assert cli.main(["chats", "chatgpt", "delete-project", "P"]) == 1
    assert "deletes a project's chats" in capsys.readouterr().out


def test_codex_cli_passes_choice_and_thread(monkeypatch):
    from orchestrator import web_codex

    seen = {}
    monkeypatch.setattr(web_codex, "session", lambda op, **kw: seen.update(op=op, kw=kw) or {"ok": True, "pressed": "Next", "step": 1, "title": "T"})
    assert cli.main(["codex", "answer", "[cloud] x", "--choice", "Next", "--step", "2"]) == 0
    assert seen["op"] == "answer" and seen["kw"]["thread"] == "[cloud] x" and seen["kw"]["choice"] == "Next" and seen["kw"]["step"] == 2
    assert web_codex.thread_id("https://chatgpt.com/local/01A17C27-82a8-7164-bc68-0412c71f103c") == "01a17c27-82a8-7164-bc68-0412c71f103c"


def test_codex_question_report_marks_secrets(capsys):
    q = {"step": 2, "steps": 3, "title": "Configure secrets", "description": None, "items": [], "options": [],
         "fields": [{"name": "DROPBOX_CLIENT_SECRET", "kind": "secret", "filled": False, "scope": "Environment"}],
         "actions": [{"label": "Skip", "enabled": True}, {"label": "Next", "enabled": False}], "humanOnly": True}
    cli._print_question(q)
    out = capsys.readouterr().out
    assert "HUMAN: secrets needed" in out and "secret DROPBOX_CLIENT_SECRET: EMPTY" in out and "Next (disabled)" in out


def test_codex_shares_the_chatgpt_login():
    from orchestrator import web

    assert web.login_name("codex-cloud") == "chatgpt"


def test_codex_new_and_answer_arguments(monkeypatch):
    from orchestrator import web_codex

    seen = {}
    monkeypatch.setattr(web_codex, "session", lambda op, **kw: seen.update(op=op, kw=kw) or {"ok": True})
    assert cli.main(["codex", "new", "--prompt", "p", "--env", "ai_engineer", "--work-in", "Cloud",
                     "--permission", "Approve for me", "--effort", "Medium", "--wait"]) == 0
    assert seen["op"] == "new" and seen["kw"]["env"] == "ai_engineer" and seen["kw"]["workIn"] == "Cloud"
    assert seen["kw"]["permission"] == "Approve for me" and seen["kw"]["effort"] == "Medium" and seen["kw"]["wait"]
    assert cli.main(["codex", "answer", "T", "--text", "use green"]) == 0
    assert seen["kw"]["text"] == "use green" and seen["kw"]["choice"] is None
    with pytest.raises(SystemExit):  # --choice and --text are exclusive
        cli.main(["codex", "answer", "T", "--choice", "red", "--text", "x"])


def test_gemini_read_accepts_notebook(monkeypatch):
    seen = {}
    monkeypatch.setattr(web_chats, "session", lambda target, op, **kw: seen.update(target=target, op=op, kw=kw) or {"ok": True})
    assert cli.main(["chats", "gemini", "read", "Branch • Art Style Generation Status", "--notebook", "Art Style"]) == 0
    assert seen == {
        "target": "gemini",
        "op": "read",
        "kw": {"chat": "Branch • Art Style Generation Status", "group": "Art Style"},
    }


def test_gemini_attention_and_answer_arguments(monkeypatch, capsys):
    seen = []
    question = {"text": "What would you like to do next?", "choices": ["Build it", "Stop"], "blocking": False}

    def session(target, op, **kw):
        seen.append((op, kw))
        if op == "attention":
            return {"ok": True, "checked": 1, "working": False,
                    "chats": [{"title": "T", "url": "u", "taskStatus": "Complete", "question": question}]}
        return {"ok": False, "reason": "no such choice", "choices": question["choices"]}

    monkeypatch.setattr(web_chats, "session", session)
    assert cli.main(["chats", "gemini", "attention", "T"]) == 0
    out = capsys.readouterr().out
    assert "question (optional): What would you like to do next?" in out and "2. Stop" in out
    assert cli.main(["chats", "gemini", "answer", "T", "--choice", "3"]) == 1
    assert "choices: Build it, Stop" in capsys.readouterr().out
    assert seen == [("attention", {"chat": "T"}), ("answer", {"chat": "T", "choice": "3", "text": None})]


def test_attention_and_answer_are_gemini_only(monkeypatch, capsys):
    monkeypatch.setattr(web_chats, "session", lambda *a, **kw: pytest.fail("must not open a browser"))
    assert cli.main(["chats", "claude", "attention"]) == 1
    assert cli.main(["chats", "chatgpt", "answer", "x", "--text", "y"]) == 1
    assert "aao codex attention" in capsys.readouterr().err


def _auto(monkeypatch, states, times):
    """Run auto_answer against scripted page states; returns (result, choices sent)."""
    sent, pages = [], iter(states)
    monkeypatch.setattr(web_chats.web, "open_target", lambda *a, **kw: (True, "", ""))
    monkeypatch.setattr(web_chats.web, "release", lambda *a, **kw: None)
    monkeypatch.setattr(web_chats.time, "sleep", lambda s: None)

    def run(target, op, **kw):
        if op == "answer":
            sent.append(kw["choice"])
            return {"ok": True}
        return {"ok": True, "id": "i", "url": "u", "answered": True, "working": False, **next(pages)}

    monkeypatch.setattr(web_chats, "run", run)
    return web_chats.auto_answer("T", times, report=lambda line: None), sent


CARD = {"kind": "card", "label": "Clarifying question card", "multi": False, "choices": ["Apple", "Banana"]}
CHOICES = {"kind": "choices", "choices": ["Build it", "Stop"]}


def test_auto_waits_then_picks_the_first_choice_each_time(monkeypatch):
    states = [{"working": True, "question": None}, {"question": CHOICES},
              {"needsAttention": True, "question": None},  # badge lags behind the last answer
              {"needsAttention": True, "question": CARD}]
    result, sent = _auto(monkeypatch, states, 2)
    assert result["ok"] and result["clicked"] == ["Build it", "Apple"] and sent == ["1", "1"]
    assert result["question"] is None


@pytest.mark.parametrize("state", [
    {"needsAttention": True, "question": {**CARD, "label": "Permission card"}},
    {"needsAttention": True, "question": {**CARD, "multi": True}},
    {"needsAttention": True, "question": {"kind": "banner", "text": "Confirm purchase", "choices": []}},
    {"question": {"kind": "text", "text": "Which one?", "choices": []}},
])
def test_auto_never_clicks_what_needs_a_human(monkeypatch, state):
    result, sent = _auto(monkeypatch, [state], 3)
    assert not result["ok"] and sent == [] and result["clicked"] == []


def test_auto_stops_when_a_turn_offers_nothing(monkeypatch):
    result, sent = _auto(monkeypatch, [{"question": None}] * 3, 1)
    assert not result["ok"] and sent == [] and "without offering choices" in result["reason"]


def test_gemini_download_lists_without_a_selection(monkeypatch, capsys):
    seen = []
    listing = {"ok": True, "files": [{"n": 1, "name": "bundle", "reply": 3}],
               "links": [{"text": "Docs", "url": "https://example.com/"}]}
    monkeypatch.setattr(web_chats, "session", lambda target, op, **kw: seen.append((op, kw)) or listing)
    assert cli.main(["chats", "gemini", "download", "T"]) == 0
    assert seen == [("files", {"chat": "T"})]
    out = capsys.readouterr().out
    assert "1. bundle" in out and "https://example.com/" in out


def test_gemini_download_saves_into_the_directory(monkeypatch, capsys, tmp_path):
    (tmp_path / "Bundle.zip").write_bytes(b"old")
    seen = {}

    def session(target, op, **kw):
        seen.update(op=op, **kw)
        return {"ok": True, "saved": [{"n": 1, "name": "bundle", "path": "x/bundle-2.zip"}]}

    monkeypatch.setattr(web_chats, "session", session)
    assert cli.main(["chats", "gemini", "download", "T", "--item", "bundle", "-o", str(tmp_path)]) == 0
    assert seen["op"] == "download" and seen["items"] == ["bundle"] and seen["all"] is False
    assert seen["existing"] == ["bundle.zip"] and seen["directory"] == tmp_path.resolve().as_posix()
    assert "saved: x/bundle-2.zip" in capsys.readouterr().out


def test_download_is_only_for_gemini(capsys):
    assert cli.main(["chats", "grok", "download", "T"]) == 1
    assert "only for gemini" in capsys.readouterr().err


@pytest.mark.parametrize("existing", [True, False])
def test_cloud_read_uses_background_tab_and_closes_only_own_browser(monkeypatch, existing):
    from contextlib import nullcontext
    from orchestrator import web

    closed = []
    monkeypatch.setattr(web, "browser_lock", lambda *a, **kw: nullcontext())

    def open_browser(target, **kwargs):
        assert kwargs["headed"] is False and kwargs["tab"] is False
        return True, "reused" if existing else "opened", ""

    def run(target, script, **kwargs):
        assert "background: true" in script and ")(root, true)" in script
        assert not kwargs["focus"] and not kwargs["use_tab"]
        assert "finally { await tab.close()" in script
        return {"ok": True}

    monkeypatch.setattr(web, "open_target", open_browser)
    monkeypatch.setattr(web, "run_script", run)
    monkeypatch.setattr(web, "_pw", lambda target, op, **kw: closed.append(op))
    assert web.background_script("claude-code-web", "async page => ({ok:true})")["ok"]
    assert closed == ([] if existing else ["close"])


def test_cloud_provider_lists_request_background_reads(monkeypatch, tmp_path):
    from orchestrator import machines, state, web
    monkeypatch.setattr(state, "STATE_DIR", tmp_path)
    calls = []

    def background(target, script, *args, **kwargs):
        calls.append(target)
        return {"ok": True, "sections": [], "threads": [{"runsOn": "local"}], "rows": []}

    monkeypatch.setattr(web, "background_script", background)
    monkeypatch.setattr(web, "open_target", lambda *a, **kw: pytest.fail("interactive browser opened"))
    assert machines.refresh_cloud_web()["ok"]
    assert calls == ["codex-cloud", "claude-code-web", "antigravity"]


def test_unverified_sidebar_does_not_erase_claude_sessions(monkeypatch, tmp_path):
    from orchestrator import machines, state, web
    monkeypatch.setattr(state, "STATE_DIR", tmp_path)
    cached = tmp_path / machines.CLAUDE_CLOUD_FILE
    cached.write_text('{"tasks":[{"id":"session_previous"}]}', encoding="utf8")
    monkeypatch.setattr(web, "background_script", lambda *a, **kw: {"loggedIn": None, "reason": "no sidebar"})
    assert machines.refresh_claude_cloud() == {"ok": False, "error": "no sidebar"}
    assert json.loads(cached.read_text())["tasks"][0]["id"] == "session_previous"
