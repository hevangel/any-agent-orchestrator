from datetime import datetime, timezone

import pytest

from orchestrator import drivers, quota_screens, quotas

NOW = datetime(2026, 11, 12, tzinfo=timezone.utc)
AGY_TOP = """Models & Quota
GEMINI MODELS
  Models within this group: Gemini Flash, Gemini Pro
  Weekly Limit Remaining
    [████] 99.44%
    Refreshes in 142h 1m
  Five Hour Limit Remaining
    [████] 100.00%
    Quota available
CLAUDE AND GPT MODELS
  Weekly Limit Remaining
    [████] 100.00%
    Quota available
  Five Hour Limit Remaining
    [████] 90.00%
    Refreshes in 2h 10m
"""
AGY_BOTTOM = """GEMINI 4 ARGON
  Gemini 4 Argon Weekly Limit
    [████] 81.25%
    Refreshes in 15h 30m
"""
KIRO = """Estimated Usage | resets on 2026-12-01 | KIRO PRO MAX
Credits (4,675.60 of 5,000 covered in plan)
[████] 93.5%
Overages
Disabled
"""


def test_kiro_credits_are_monthly_usage_not_context():
    (window,) = quota_screens.parse_screen("kiro", KIRO, NOW)
    assert window["name"] == "monthly"
    assert window["used_pct"] == pytest.approx(93.512)
    assert window["remaining_pct"] == 6.5
    assert window["used_credits"] == 4675.6 and window["limit_credits"] == 5000
    assert window["reset_text"] == "resets on 2026-12-01" and window["reset_estimated"]
    assert window["resets_at"] == datetime(2026, 12, 1).astimezone().astimezone(timezone.utc).isoformat()
    assert not quota_screens.parse_screen("kiro", "Context 93.5% used")
    assert not quota_screens.parse_screen("kiro", KIRO.replace("5,000", "0"))


def test_antigravity_groups_remaining_and_relative_reset():
    windows = quota_screens.parse_screen("antigravity", AGY_TOP + AGY_BOTTOM, NOW)
    assert len(windows) == 5
    assert [(w["scope"], w["name"], w["used_pct"]) for w in windows] == [
        ("Gemini", "weekly", 0.56), ("Gemini", "5-hour", 0),
        ("Claude/GPT", "weekly", 0), ("Claude/GPT", "5-hour", 10), ("Argon", "weekly", 18.75)]
    assert windows[0]["resets_at"] == "2026-11-17T22:01:00+00:00"
    assert windows[1]["resets_at"] is None
    assert not quota_screens.parse_screen("antigravity", "GEMINI MODELS\nContext remaining 25%")


def test_panel_reader_captures_all_pages_and_closes_only_its_tab(monkeypatch):
    calls, page = [], [AGY_TOP]

    def herdr(machine, *args, **kwargs):
        calls.append(args)
        if args[:2] == ("workspace", "list"):
            return True, {"result": {"workspaces": [{"label": "aao-quotas", "workspace_id": "shared"}]}}, None
        if args[:2] == ("tab", "create"):
            return True, {"result": {"tab": {"tab_id": "own"}, "root_pane": {"pane_id": "own:p1"}}}, None
        if args[:2] == ("agent", "read"):
            return True, {"result": {"text": page[0]}}, None
        if args[:2] == ("agent", "send-keys"):
            page[0] = AGY_BOTTOM
        return True, {}, None

    monkeypatch.setattr(drivers, "_herdr", herdr)
    monkeypatch.setattr(drivers, "start_interactive", lambda *a, **kw: ("reader", None, "", []))
    monkeypatch.setattr(quota_screens.time, "sleep", lambda _: None)
    result = quota_screens.read_quota("antigravity")
    assert not result["error"] and result["accounts"][0]["provider"] == "agy"
    assert len(result["accounts"][0]["windows"]) == 5
    assert ("agent", "send-keys", "reader", *("down",) * 20) in calls
    assert calls[-1] == ("tab", "close", "own")


# Antigravity's panel after Argon joined the Gemini group (29 lines): the scrolled page starts
# below the CLAUDE AND GPT MODELS heading, and a spent weekly limit disables the 5-hour limit.
AGY_NEW_TOP = """└ Models & Quota
  Account: someone@example.com
GEMINI MODELS
  Models within this group: Gemini 4 Neon, Gemini 4 Carbon, Gemini 4 Argon, Gemini 4 Hydrogen
  Weekly Limit Remaining
    [████] 99.19%
    Refreshes in 159h 57m
  Five Hour Limit Remaining
    [████] 100.00%
    Quota available
CLAUDE AND GPT MODELS
  Models within this group: Claude Opus 5.5, Claude Sonnet 5.5, GPT-OSS 120B
  Weekly Limit Remaining
  (1–16 of 29 lines)
"""
AGY_NEW_SCROLLED = """└ Models & Quota
  Account: someone@example.com
  Models within this group: Claude Opus 5.5, Claude Sonnet 5.5, GPT-OSS 120B
  Weekly Limit Remaining
    [░░░░] 0.00%
    Refreshes in 18h 29m
  Five Hour Limit Remaining
    Disabled: You have hit your weekly limit, the 5-hour limit does not currently apply. Your
  │Within each group, models share a weekly limit and a 5-hour limit.
  (14–29 of 29 lines)
"""


def test_antigravity_scrolled_page_without_its_heading_uses_the_models_line():
    assert [(w["scope"], w["name"], w["used_pct"]) for w in quota_screens.parse_screen("antigravity", AGY_NEW_TOP, NOW)] == [
        ("Gemini", "weekly", 0.81), ("Gemini", "5-hour", 0)]
    (claude,) = quota_screens.parse_screen("antigravity", AGY_NEW_SCROLLED, NOW)
    assert (claude["scope"], claude["name"], claude["used_pct"]) == ("Claude/GPT", "weekly", 100)
    assert claude["resets_at"] == "2026-11-12T18:29:00+00:00"
    gemini_only = AGY_NEW_SCROLLED.replace("Claude Opus 5.5, Claude Sonnet 5.5, GPT-OSS 120B", "Gemini 4 Neon")
    assert quota_screens.parse_screen("antigravity", gemini_only, NOW)[0]["scope"] == "Gemini"


def _paged_reader(monkeypatch, top, scrolled):
    calls, page = [], [top]

    def herdr(machine, *args, **kwargs):
        calls.append(args)
        if args[:2] == ("workspace", "list"):
            return True, {"result": {"workspaces": [{"label": "aao-quotas", "workspace_id": "shared"}]}}, None
        if args[:2] == ("tab", "create"):
            return True, {"result": {"tab": {"tab_id": "own"}, "root_pane": {"pane_id": "own:p1"}}}, None
        if args[:2] == ("agent", "read"):
            return True, {"result": {"text": page[0]}}, None
        if args[:2] == ("agent", "send-keys"):
            page[0] = scrolled
        return True, {}, None

    monkeypatch.setattr(drivers, "_herdr", herdr)
    monkeypatch.setattr(drivers, "start_interactive", lambda *a, **kw: ("reader", None, "", []))
    monkeypatch.setattr(quota_screens.time, "sleep", lambda _: None)
    return calls


def test_panel_reader_merges_a_scrolled_page_without_its_heading(monkeypatch):
    calls = _paged_reader(monkeypatch, AGY_NEW_TOP, AGY_NEW_SCROLLED)
    result = quota_screens.read_quota("antigravity")
    assert result["error"] is None
    assert [(w["scope"], w["name"]) for w in result["accounts"][0]["windows"]] == [
        ("Gemini", "weekly"), ("Gemini", "5-hour"), ("Claude/GPT", "weekly")]
    assert calls[-1] == ("tab", "close", "own")


def test_unreadable_later_page_keeps_the_pages_already_read(monkeypatch):
    _paged_reader(monkeypatch, AGY_NEW_TOP, "(14–29 of 29 lines)\nsomething new")
    result = quota_screens.read_quota("antigravity")
    assert result["error"] is None
    assert [(w["scope"], w["name"]) for w in result["accounts"][0]["windows"]] == [("Gemini", "weekly"), ("Gemini", "5-hour")]


def test_kiro_launches_chat_before_permission_arguments(monkeypatch):
    launches = []

    def herdr(machine, *args, **kwargs):
        if args[:2] == ("workspace", "list"):
            return True, {"result": {"workspaces": [{"label": "aao-quotas", "workspace_id": "shared"}]}}, None
        if args[:2] == ("tab", "create"):
            return True, {"result": {"tab": {"tab_id": "own"}, "root_pane": {"pane_id": "own:p1"}}}, None
        return True, {"result": {"text": KIRO}}, None

    def start(cli, machine, pane, args, **kwargs):
        launches.append(args)
        return "reader", None, "", []

    monkeypatch.setattr(drivers, "_herdr", herdr)
    monkeypatch.setattr(drivers, "start_interactive", start)
    monkeypatch.setattr(quota_screens.time, "sleep", lambda _: None)
    result = quota_screens.read_quota("kiro")
    assert launches[0][0] == "chat" and "--trust-workspace" in launches[0]
    assert result["accounts"][0]["plan"] == "KIRO PRO MAX"


def test_external_collectors_never_receive_sslkeylogfile(monkeypatch):
    monkeypatch.setenv("SSLKEYLOGFILE", "unsafe-pipe")
    monkeypatch.setattr(quotas, "collect_screen_accounts", lambda rows, errors: rows)
    monkeypatch.setattr(quotas, "collect_web_accounts", lambda rows, errors: rows)
    monkeypatch.setattr(quotas, "collect_copilot_accounts", lambda rows, errors, env=None: rows)
    monkeypatch.setattr(quotas, "from_codex_logs", lambda: [])
    captured = []

    def run(args, **kwargs):
        captured.append(kwargs["env"])
        return True, "[]", None

    monkeypatch.setattr(quotas, "_run", run)
    quotas.collect()
    assert len(captured) == 1 and all("SSLKEYLOGFILE" not in env for env in captured)


def test_deepseek_and_devin_are_never_reported(monkeypatch):
    rows = [{"provider": p, "windows": []} for p in ("deepseek", "devin", "copilot")]
    monkeypatch.setattr(quotas, "_run", lambda args, **kw: (True, "[]", None))
    monkeypatch.setattr(quotas, "from_quota_cli", lambda records: rows)
    monkeypatch.setattr(quotas, "collect_screen_accounts", lambda rows, errors: rows)
    monkeypatch.setattr(quotas, "collect_web_accounts", lambda rows, errors: rows)
    monkeypatch.setattr(quotas, "collect_copilot_accounts", lambda rows, errors, env=None: rows)
    monkeypatch.setattr(quotas, "collect_zai_accounts", lambda rows, errors, env=None: rows)
    monkeypatch.setattr(quotas, "collect_command_accounts", lambda rows, errors: rows)
    monkeypatch.setattr(quotas, "from_codex_logs", lambda: [])
    assert [a["provider"] for a in quotas.collect()["accounts"]] == ["copilot"]
