import pytest

from orchestrator import agent_questions as qa, fleet


def test_menu_requires_active_controls():
    assert qa.terminal_question("Examples\n1. first\n2. second") is None
    assert qa.terminal_question("Enter password\n> 1. A\n  2. B\nEnter to select") is None


def test_paged_menu(monkeypatch):
    state = {"step": 2, "cursor": 0}
    sent = []

    def read(*args, **kwargs):
        step = state["step"]
        options = ["A", "B"]
        menu = [f"{'>' if i == state['cursor'] else ' '} {i+1}. {label}" for i, label in enumerate(options)]
        return {"ok": True, "text": "\n".join([f"Question {step} of 2 left/right", *menu, "Enter to select"])}

    def key(machine, target, k):
        if k == "enter":
            sent.append((state["step"], state["cursor"]))
            state["cursor"] = 0
        elif k in ("left", "right"):
            state["step"] += 1 if k == "right" else -1
        else:
            state["cursor"] += 1 if k == "down" else -1

    monkeypatch.setattr(fleet, "read_agent_log", read)
    monkeypatch.setattr(qa, "_key", key)
    result = qa.inspect("test")
    assert len(result["questions"]) == 2 and state["step"] == 2
    token = result["revision"]
    for rev, answers in [("stale", [1, 0]), (token, [1]), (token, [1, 2])]:
        assert not qa.answer("test", "local", rev, answers)["ok"]
    assert not sent
    assert qa.answer("test", "local", token, [1, 0])["ok"]
    assert sent == [(1, 1), (2, 0)]


def test_cloud_validation():
    questions = [{"multiple": True, "options": ["x", "y"]}, {"free": True, "options": []}]
    qa.validate(questions, [[0, 1], "ok"])
    for answers in [[[False], "yes"], [[0], " "], [[], "hi"]]:
        with pytest.raises(ValueError):
            qa.validate(questions, answers)
    with pytest.raises(ValueError):
        qa.validate([{"manual": True, "free": True}], ["no"])


def test_auto_approve_matching():
    cmd_q = {"prompt": "Do you want to run this command?\npytest -q", "options": ["Yes", "Yes, and don't ask again", "No"], "total": 1}
    assert qa.is_run_command_prompt(cmd_q)
    assert qa.yes_option_index(cmd_q) == 0

    allow_q = {"prompt": "Run this command?\nls -la", "options": ["No", "Yes, allow once"], "total": 1}
    assert qa.is_run_command_prompt(allow_q)
    assert qa.yes_option_index(allow_q) == 1

    # Never auto-approve "always" / "don't ask again" when there is no plain Yes
    always_only = {"prompt": "Do you want to run this command?\nrm a", "options": ["Yes, always allow", "No"], "total": 1}
    assert qa.is_run_command_prompt(always_only)
    assert qa.yes_option_index(always_only) is None

    # Reject non-command, secret, trust, multi-question, manual, and multi-select prompts
    assert not qa.is_run_command_prompt({"prompt": "Which framework?", "options": ["Yes", "No"], "total": 1})
    assert not qa.is_run_command_prompt({"prompt": "Enter password to run this command?", "options": ["Yes", "No"], "total": 1})
    assert not qa.is_run_command_prompt({"prompt": "Trust this folder? Do you want to run this command?", "options": ["Yes", "No"], "total": 1})
    assert not qa.is_run_command_prompt({**cmd_q, "total": 2})
    assert not qa.is_run_command_prompt({**cmd_q, "manual": True})
    assert not qa.is_run_command_prompt({**cmd_q, "multiple": True})


def test_auto_approve_prefs_and_tick(tmp_path, monkeypatch):
    monkeypatch.setattr(qa, "PREFS_FILE", tmp_path / "agent_prefs.json")
    assert not qa.is_auto_approve("agent-a", "local")
    qa.set_auto_approve("agent-a", "local", True)
    assert qa.is_auto_approve("agent-a", "local")
    assert not qa.is_auto_approve("agent-b", "local")

    screen = {"text": "Do you want to run this command?\npytest -q\n> 1. Yes\n  2. No\nEnter to select", "cursor": 0}
    sent = []

    def fake_read(*args, **kwargs):
        return {"ok": True, "text": screen["text"]}

    def fake_key(machine, target, key):
        sent.append((machine, target, key))

    monkeypatch.setattr(fleet, "read_agent_log", fake_read)
    monkeypatch.setattr(qa, "_key", fake_key)

    res = qa.tick_auto_approve()
    assert len(res) == 1 and res[0]["ok"] and res[0]["approved"] == 1
    assert sent == [("local", "agent-a", "enter")]

    qa.set_auto_approve("agent-a", "local", False)
    assert not qa.is_auto_approve("agent-a", "local")
    assert qa.tick_auto_approve() == []


def test_auto_approve_skips_non_command_question(monkeypatch):
    sent = []
    monkeypatch.setattr(fleet, "read_agent_log", lambda *a, **k: {
        "ok": True, "text": "Which color do you prefer?\n> 1. Yes\n  2. No\nEnter to select"
    })
    monkeypatch.setattr(qa, "_key", lambda m, t, k: sent.append(k))
    res = qa.auto_approve_once("agent-x", "local")
    assert res["ok"] and res["approved"] == 0
    assert sent == []
