import json

import pytest

from orchestrator import quotas, tui
from orchestrator.config import Account

PRO_RESPONSE = {
    "code": 200,
    "msg": "Operation successful",
    "success": True,
    "data": {
        "level": "pro",
        "limits": [
            {
                "type": "TIME_LIMIT",
                "unit": 5,
                "number": 1,
                "usage": 1000,
                "currentValue": 8,
                "remaining": 992,
                "percentage": 1,
                "nextResetTime": 1796366569998,
                "usageDetails": [
                    {"modelCode": "search-prime", "usage": 8},
                    {"modelCode": "web-reader", "usage": 0},
                    {"modelCode": "zread", "usage": 0},
                ],
            },
            {
                "type": "TOKENS_LIMIT",
                "unit": 3,
                "number": 5,
                "percentage": 1,
                "nextResetTime": 1796313261982,
            },
            {
                "type": "TOKENS_LIMIT",
                "unit": 6,
                "number": 1,
                "percentage": 12,
                "nextResetTime": 1796885018984,
            },
        ],
    },
}


def test_zai_quota_parses_tokens_and_mcp_windows():
    row = quotas.from_zai_quota(PRO_RESPONSE, now="2026-12-03T15:20:00Z")
    assert (row["provider"], row["plan"], row["status"], row["source"]) == ("zcode", "Pro", "live", "zai-api")
    assert [(w["scope"], w["name"], w["seconds"], w["used_pct"]) for w in row["windows"]] == [
        (None, "5-hour", 18000, 1.0),
        (None, "weekly", 604800, 12.0),
        ("MCP", "monthly", 2592000, 0.8),
    ]
    five_h, weekly, mcp = row["windows"]
    assert five_h["remaining_pct"] == 99.0 and five_h["resets_at"] == "2026-12-03T15:54:21Z"
    assert weekly["remaining_pct"] == 88.0 and weekly["resets_at"] == "2026-12-10T06:43:38Z"
    assert (mcp["used"], mcp["remaining"], mcp["limit"]) == (8, 992, 1000)
    assert mcp["resets_at"] == "2026-12-04T06:42:49Z"


def test_zai_quota_no_coding_plan_and_error_responses():
    no_plan = quotas.from_zai_quota({"code": 500, "success": False, "msg": "当前用户不存在coding plan"})
    assert no_plan["status"] == "unavailable" and no_plan["windows"] == [] and "Coding Plan" in no_plan["error"]
    with pytest.raises(ValueError, match="unauthorized"):
        quotas.from_zai_quota({"code": 401, "success": False, "msg": "unauthorized"})


def test_zai_api_key_discovery_order(tmp_path):
    assert quotas._zai_api_key(env={}, home=str(tmp_path)) is None

    opencode = tmp_path / ".local" / "share" / "opencode" / "auth.json"
    opencode.parent.mkdir(parents=True)
    opencode.write_text(json.dumps({"zai-coding-plan": {"key": "from-opencode"}}), encoding="utf-8")
    assert quotas._zai_api_key(env={}, home=str(tmp_path)) == "from-opencode"

    zai_auth = tmp_path / ".zai" / "auth.json"
    zai_auth.parent.mkdir(parents=True)
    zai_auth.write_text(json.dumps({"apiKey": "from-zai-auth"}), encoding="utf-8")
    assert quotas._zai_api_key(env={}, home=str(tmp_path)) == "from-zai-auth"

    assert quotas._zai_api_key(env={"GLM_API_KEY": "from-glm"}, home=str(tmp_path)) == "from-glm"
    assert quotas._zai_api_key(env={"ZAI_API_KEY": "from-env", "GLM_API_KEY": "from-glm"}, home=str(tmp_path)) == "from-env"


def test_zai_collector_replaces_quota_cli_and_keeps_on_failure(monkeypatch):
    import orchestrator.config as cfg
    import orchestrator.state as state

    monkeypatch.delenv("AAO_QUOTA_ZAI", raising=False)
    monkeypatch.setattr(quotas, "_zai_api_key", lambda env=None, home=None: "k-test")
    monkeypatch.setattr(cfg, "accounts", lambda settings=None: [])
    seen = {}

    def fake_get(url, headers=None, timeout=30):
        seen.update(url=url, auth=headers["Authorization"])
        return PRO_RESPONSE

    monkeypatch.setattr(state, "http_get_json", fake_get)
    cli_row = {"provider": "zcode", "account": None, "windows": [{"name": "5h"}], "source": "quota-cli"}
    errors = {}
    rows = quotas.collect_zai_accounts([cli_row], errors)
    assert [r["source"] for r in rows] == ["zai-api"] and not errors
    assert seen == {"url": quotas.ZAI_QUOTA_URL, "auth": "Bearer k-test"}

    def broken(*_a, **_k):
        raise OSError("HTTP 401")

    monkeypatch.setattr(state, "http_get_json", broken)
    rows = quotas.collect_zai_accounts([cli_row], errors)
    assert rows == [cli_row] and errors["zai-api"] == "HTTP 401"


def test_zai_collector_opt_out_and_configured_account(monkeypatch):
    import orchestrator.config as cfg
    import orchestrator.state as state

    monkeypatch.delenv("AAO_QUOTA_ZAI", raising=False)
    monkeypatch.setattr(quotas, "_zai_api_key", lambda env=None, home=None: None)
    monkeypatch.setattr(cfg, "accounts", lambda settings=None: [])
    assert quotas.collect_zai_accounts([], {}) == []

    acct = Account(id="zai_pro", agent="zcode", plan="pro", tier="paid", secret_env="MY_ZAI_KEY", hosts=("local",))
    monkeypatch.setattr(cfg, "accounts", lambda settings=None: [acct])
    monkeypatch.setattr(state, "http_get_json", lambda url, headers=None, timeout=30: PRO_RESPONSE)
    rows = quotas.collect_zai_accounts([], {}, env={"MY_ZAI_KEY": "k-acct"})
    assert len(rows) == 1 and rows[0]["aao_account"] == "zai_pro" and rows[0]["plan"] == "Pro"

    monkeypatch.setenv("AAO_QUOTA_ZAI", "0")
    monkeypatch.setattr(quotas, "_zai_api_key", lambda env=None, home=None: pytest.fail("key read while disabled"))
    assert quotas.collect_zai_accounts([], {}) == []


def test_tui_renders_zai_quota_row():
    row = quotas.from_zai_quota(PRO_RESPONSE, now="2026-12-03T15:20:00Z")
    summary, detail = tui.render_quotas_renderables({"accounts": [row], "errors": {}})
    assert summary.row_count >= 1
    assert "zcode" in detail.plain and "Pro" in detail.plain and "zai-api" in detail.plain
