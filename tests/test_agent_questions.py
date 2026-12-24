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
