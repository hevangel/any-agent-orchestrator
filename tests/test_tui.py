import asyncio
from datetime import datetime, timedelta, timezone

from orchestrator import cli, tui


def _sample_bundle():
    future = (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return {
        "projects": {
            "projects": [{
                "id": "demo",
                "title": "Demo",
                "description": "Parent project",
                "github_project": {"owner": "me", "number": 1, "url": "https://github.com/users/me/projects/1"},
                "repo": {
                    "name": "me/demo",
                    "locations": [{"id": "local", "kind": "checkout", "machine": "local", "path": "B:\\demo", "preferred": True}],
                    "submodules": [{
                        "path": "child",
                        "name": "me/child",
                        "locations": [{"id": "vm", "kind": "cloud-vm", "machine": "codex-cloud", "path": "/workspace/child"}],
                    }],
                    "external": [{"path": "external/ref", "name": "other/ref"}],
                },
                "warnings": [],
            }]
        },
        "machines": {
            "machines": [
                {"label": "local", "class": "local", "status": "live", "host": {"os": "Windows", "arch": "AMD64", "cpu_count": 8, "cpu_percent": 12.5, "memory": {"total": 16 * 1024 ** 3, "available": 8 * 1024 ** 3}, "disks": [{"mount": "B:\\", "used": 100 * 1024 ** 3, "total": 500 * 1024 ** 3, "free": 400 * 1024 ** 3}]}, "herdr": {"agents": [{"agent": "claude", "status": "idle", "title": "main", "cwd": "B:\\repo"}]}},
                {"label": "codex-cloud", "class": "cloud", "status": "live", "counts": {"running": 1}, "tasks": [{"id": "t1", "title": "Fix bug", "state": "running", "repo": "me/demo"}]},
            ]
        },
        "quotas": {
            "accounts": [{
                "provider": "claude",
                "plan": "Max",
                "status": "live",
                "source": "herdr",
                "retrieved_at": datetime.now(timezone.utc).isoformat(),
                "plan_price": {"monthly": 100, "currency": "USD"},
                "windows": [{"name": "weekly", "seconds": 604800, "used_pct": 25, "remaining_pct": 75, "resets_at": future}],
            }],
            "errors": {},
        },
        "usage": {
            "by_day_machine_agent_model": [{"day": today, "machine": "local", "agent": "claude", "model": "claude-sonnet-4", "input": 1000, "cache_write_5m": 200, "cache_write_1h": 0, "cache_read": 5000, "output": 500, "requests": 2, "credits": 0, "cost_usd": 0.12, "priced": True}],
            "sessions": [{"last_ts": datetime.now(timezone.utc).isoformat(), "machine": "local", "agent": "claude", "project": "demo", "models": ["claude-sonnet-4"], "input": 1000, "cache_write_5m": 200, "cache_write_1h": 0, "cache_read": 5000, "output": 500, "cost_usd": 0.12}],
        },
        "free": {"updated_at": datetime.now(timezone.utc).isoformat(), "sources": [{"provider": "OpenRouter", "offer": "Free tier", "kind": "free-tier", "amount": "50 req/day", "agent_ids": ["opencode"], "expires": None, "status": "active", "verified_at": today}]},
        "prices": {
            "updated_at": today,
            "models": [{"model": "claude-sonnet-4", "provider": "anthropic", "effective_from": today, "prices": {"input": 3.0, "cache_write_5m": 3.75, "cache_write_1h": 6.0, "cache_read": 0.3, "output": 15.0}}],
            "plans": {"updated_at": today, "plans": [{"vendor": "anthropic", "plan": "Max", "monthly": 100, "currency": "USD", "effective_from": today, "verified_at": today}]},
        },
    }


def test_tui_renderers_handle_missing_and_populated():
    for fn in (tui.render_projects_text, tui.render_machines_text):
        assert fn({"missing": True}).plain
    for fn in (tui.render_quotas_renderables, tui.render_usage_renderables, tui.render_free_renderables, tui.render_prices_renderables):
        assert fn({"missing": True})

    bundle = _sample_bundle()
    proj_txt = tui.render_projects_text(bundle["projects"]).plain
    assert "me/demo" in proj_txt and "B:\\demo" in proj_txt and "codex-cloud" in proj_txt
    mach_txt = tui.render_machines_text(bundle["machines"]).plain
    assert "THIS COMPUTER" in mach_txt and "CLOUD AGENTS" in mach_txt
    assert "[idle]" in mach_txt and "[running]" in mach_txt
    assert len(tui.render_quotas_renderables(bundle["quotas"])) == 2
    assert len(tui.render_usage_renderables(bundle["usage"], 30)) == 4
    assert len(tui.render_free_renderables(bundle["free"])) == 1
    assert len(tui.render_prices_renderables(bundle["prices"])) == 3


def test_tui_app_actions_and_compose(monkeypatch):
    monkeypatch.setattr(tui, "load_snapshot_bundle", _sample_bundle)
    app = tui.DashboardTUI(initial_tab="projects", refresh=False)
    assert app.initial_tab == "projects"
    assert app.range_days == 30
    app.reload_views = lambda **kw: None
    app.action_cycle_range()
    assert app.range_days == 90
    app.action_cycle_range()
    assert app.range_days == 7
    app.action_cycle_range()
    assert app.range_days == 30
    start_theme = app.theme
    app.action_toggle_dark()
    assert app.theme != start_theme


def test_cli_tui_command(monkeypatch):
    seen = {}
    monkeypatch.setattr(tui, "run_tui", lambda tab, refresh: seen.update({"tab": tab, "refresh": refresh}))
    rc = cli.main(["tui", "--tab", "quotas", "--no-refresh"])
    assert rc in (0, None)
    assert seen == {"tab": "quotas", "refresh": False}


def test_quotas_top_bar_hides_copilot_completions():
    future = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()
    data = {
        "accounts": [{
            "provider": "copilot",
            "plan": "Pro",
            "status": "live",
            "source": "copilot-api",
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "windows": [
                {"scope": "Premium requests", "name": "monthly", "seconds": 2592000, "used_pct": 10, "remaining_pct": 90, "resets_at": future},
                {"scope": "Completions", "name": "monthly", "seconds": 2592000, "used_pct": 5, "remaining_pct": 95, "resets_at": future},
            ],
        }],
        "errors": {},
    }
    summary, detail = tui.render_quotas_renderables(data)
    windows_in_top_bar = summary.columns[2]._cells
    assert any("Premium requests" in c for c in windows_in_top_bar)
    assert not any("Completions" in c for c in windows_in_top_bar)
    assert "Completions" in detail.plain
