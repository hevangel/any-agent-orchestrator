from orchestrator import config
from orchestrator.state import ROOT


def example():
    return config.read_config(ROOT / "example_config.json")


def test_example_config_is_valid():
    doc = example()
    assert config.validate_document(doc) == []
    assert config.validate(config.Settings(env={}, config=doc)) == []


def test_flatten_names_match_the_settings_the_code_reads():
    flat = config.flatten(example())
    assert flat["AAO_HOSTS"] == "devbox,gpu-box,nas"
    assert flat["AAO_HOST_devbox_SSH"] == "user@devbox.example.com"
    assert "AAO_HOST_nas_HERDR" not in flat
    assert flat["AAO_ACCOUNT_cursor_api_SECRET_ENV"] == "CURSOR_KEY_2"
    assert flat["AAO_WEB_HEADED"] == "1" and flat["AAO_TRUST_FOLDERS"] == "1"
    assert flat["AAO_E2E_MODEL_hermes"].startswith("openrouter:")
    assert flat["AAO_DISPATCH_WORKERS"].startswith("[")


def test_environment_overrides_config_json():
    s = config.Settings(env={"AAO_WEB_HEADED": "0"}, config=example())
    assert s.get("AAO_WEB_HEADED") == "0"
    assert s.get("AAO_WEB_BROWSER") == "chrome"


def test_empty_quota_lists_mean_none():
    flat = config.flatten({"quotas": {"screen_agents": [], "web_targets": []}})
    assert flat["AAO_QUOTA_SCREEN_AGENTS"] == "none" and flat["AAO_QUOTA_WEB_TARGETS"] == "none"


def test_flat_round_trip_keeps_every_setting():
    flat = config.flatten(example())
    doc, skipped = config.from_flat(flat)
    assert skipped == []
    assert config.flatten(doc) == flat


def test_migrate_old_dotenv(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# comment\nAAO_HOSTS=box,nas\nAAO_HOST_box_SSH=u@box  # inline\nAAO_HOST_box_HERDR=box\n"
                   "AAO_HOST_box_CLIS=claude,codex\nAAO_HOST_nas_OS=freebsd\nAAO_ACCOUNTS=c\n"
                   "AAO_ACCOUNT_c_AGENT=claude\nAAO_ACCOUNT_c_PRIORITY=3\nAAO_ACCOUNT_c_MONTHLY_USD=20\n"
                   "AAO_ACCOUNT_c_HOSTS=local,box\nAAO_WEB_HEADED=0\nAAO_QUOTA_WEB_TARGETS=none\n"
                   "AAO_E2E_TIMEOUT=90\nAAO_E2E_MODEL_hermes=m:free\nGH_TOKEN=secret\n", encoding="utf-8")
    doc, skipped = config.from_flat(config.read_dotenv(env))
    assert doc["hosts"] == {"box": {"ssh": "u@box", "herdr": "box", "clis": ["claude", "codex"]},
                            "nas": {"os": "freebsd"}}
    assert doc["accounts"]["c"] == {"agent": "claude", "hosts": ["local", "box"], "priority": 3, "monthly_usd": 20.0}
    assert doc["web"]["headed"] is False and doc["quotas"]["web_targets"] == []
    assert doc["e2e"] == {"timeout": 90, "models": {"hermes": "m:free"}}
    assert skipped == ["GH_TOKEN"]          # secrets are never copied into config.json
    assert config.validate_document(doc) == []


def test_validate_document_reports_unknown_names():
    problems = config.validate_document({"schema": "x", "hostz": {}, "web": {"headles": True},
                                         "hosts": {"a": {"sshh": "b"}}})
    assert any("schema" in p for p in problems)
    assert any("hostz" in p for p in problems)
    assert any("web.headles" in p for p in problems)
    assert any("hosts.a.sshh" in p for p in problems)


def test_write_config_orders_sections(tmp_path):
    path = config.write_config({"e2e": {}, "hosts": {}, "schema": config.SCHEMA}, tmp_path / "c.json")
    assert list(config.read_config(path)) == ["schema", "hosts", "e2e"]
