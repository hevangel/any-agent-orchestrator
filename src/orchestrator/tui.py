"""Terminal UI (Textual) for the Agent Fleet dashboard."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

from rich.markup import escape
from rich.table import Table
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.widgets import Footer, Header, Static, TabbedContent, TabPane

from orchestrator import server
from orchestrator.collect import COLLECTORS
from orchestrator.plan_prices import PLANS_FILE
from orchestrator.state import read_json

TAB_ORDER = [
    ("projects", "Projects"),
    ("machines", "Machines"),
    ("quotas", "Quotas"),
    ("usage", "Tokens & cost"),
    ("free", "Free tokens"),
    ("prices", "Price"),
]
WEEKS_PER_MONTH = 52 / 12


def _fmt_gib(b):
    return "?" if b is None else f"{b / 1024 ** 3:.1f} GiB"


def _fmt_tok(n):
    if n is None:
        return "—"
    if n >= 1e9:
        return f"{n / 1e9:.2f}B"
    if n >= 1e6:
        return f"{n / 1e6:.2f}M"
    if n >= 1e3:
        return f"{n / 1e3:.1f}k"
    return str(int(n))


def _fmt_usd(v):
    if v is None:
        return "—"
    return f"${v:.2f}" if v >= 10 else (f"${v:.2f}" if v >= 0.01 else f"${v:.4f}")


def _fmt_money(v, cur="USD"):
    if v is None:
        return "—"
    sym = {"USD": "$", "CAD": "CA$", "EUR": "€", "GBP": "£"}.get(cur, f"{cur} ")
    return f"{sym}{round(v)}" if abs(v - round(v)) < 0.005 else f"{sym}{v:.2f}"


def _parse_iso(ts):
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _ago(ts):
    dt = _parse_iso(ts)
    if not dt:
        return str(ts or "—")
    s = max(0, int((datetime.now(timezone.utc) - dt).total_seconds()))
    if s < 60:
        return f"{s}s ago"
    if s < 3600:
        return f"{s // 60}m ago"
    if s < 86400:
        return f"{s // 3600}h ago"
    return f"{s // 86400}d ago"


def _countdown(ts):
    dt = _parse_iso(ts)
    if not dt:
        return "—"
    s = max(0, int((dt - datetime.now(timezone.utc)).total_seconds()))
    d, rem = divmod(s, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m"
    return f"{m}m"


def _bar(pct, width=22):
    if pct is None:
        return "[dim]" + "░" * width + "  —[/]"
    clamped = max(0.0, min(100.0, float(pct)))
    filled = round(width * clamped / 100.0)
    color = "red" if clamped >= 95 else ("yellow" if clamped >= 80 else "cyan")
    return f"[{color}]{'█' * filled}[/][dim]{'░' * (width - filled)}[/] {clamped:5.1f}%"


def _status_badge(status):
    s = str(status or "unknown")
    color = {
        "live": "green",
        "ok": "green",
        "ready": "green",
        "stale": "yellow",
        "degraded": "yellow",
        "untracked": "dim",
        "error": "red",
        "offline": "red",
    }.get(s, "cyan")
    return f"[{color}]● {escape(s)}[/]"


def load_snapshot_bundle():
    """Load all 6 dashboard payloads from disk (projects, snapshots, data tables)."""
    prices = read_json(server.API_FILES["prices"])
    if isinstance(prices, dict):
        prices = {**prices, "plans": read_json(PLANS_FILE) or {"missing": True}}
    return {
        "projects": server.projects_payload(),
        "machines": read_json(server.API_FILES["machines"]) or {"missing": True},
        "quotas": read_json(server.API_FILES["quotas"]) or {"missing": True},
        "usage": read_json(server.API_FILES["usage"]) or {"missing": True},
        "free": read_json(server.API_FILES["free-tokens"]) or {"missing": True},
        "prices": prices or {"missing": True},
    }


def _format_locations(locs):
    if not locs:
        return "[dim]no checkout configured[/]"
    parts = []
    for loc in locs:
        machine = escape(str(loc.get("machine") or loc.get("provider") or "unknown"))
        kind = loc.get("kind")
        kind_s = f" [dim]({escape(kind)})[/]" if kind and kind != "checkout" else ""
        target = loc.get("path") or loc.get("url") or loc.get("session_id") or loc.get("env_id") or ""
        pref = "*" if loc.get("preferred") else ""
        parts.append(f"[bold]{machine}{pref}[/]{kind_s}: [cyan]{escape(str(target))}[/]")
    return "  |  ".join(parts)


def render_projects_text(data) -> Text:
    items = (data or {}).get("projects") or []
    if not items:
        return Text.from_markup("[dim]No projects configured. Add one JSON file per project in projects/.[/]")
    lines = [
        "[dim]Projects in projects/*.json with checkout machine/path pairs from workspace/project-location.json.[/]\n"
    ]

    def walk(node, indent=""):
        subs = node.get("submodules") or []
        ext = node.get("external") or []
        if indent:
            lines.append(f"{indent}[bold]{escape(str(node.get('path') or ''))}[/]  {escape(str(node.get('name') or node.get('url') or ''))}")
            lines.append(f"{indent}  {_format_locations(node.get('locations'))}")
        else:
            lines.append(f"  {_format_locations(node.get('locations'))}")
        for sub in subs:
            walk(sub, indent + "  ")
        if ext:
            lines.append(f"{indent}  [dim]+ {len(ext)} external reference(s) (not owned)[/]")

    for p in items:
        gp = p.get("github_project") or {}
        repo = p.get("repo") or {}
        gp_str = f"GitHub Project #{gp['number']}" if gp.get("number") else "[red]No GitHub Project yet[/]"
        lines.append(f"[bold magenta]{escape(str(p.get('title') or p.get('id')))}[/]  [dim]({gp_str} · {escape(str(repo.get('name') or ''))})[/]")
        if p.get("description"):
            lines.append(f"  [dim]{escape(str(p['description']))}[/]")
        walk(repo, "")
        for w in p.get("warnings") or []:
            lines.append(f"  [red]! {escape(str(w))}[/]")
        if p.get("notes"):
            lines.append(f"  [dim]{escape(str(p['notes']))}[/]")
        lines.append("")
    return Text.from_markup("\n".join(lines))


def render_machines_text(data) -> Text:
    if not data or data.get("missing"):
        return Text.from_markup("[dim]No machine snapshot yet. Run: uv run aao collect machines[/]")
    machines = data.get("machines") or []
    groups = [("local", "THIS COMPUTER"), ("ssh", "SSH MACHINES (HERDR)"), ("cloud", "CLOUD AGENTS (AI LABS)")]
    lines = []
    for cls, title in groups:
        ms = [m for m in machines if m.get("class") == cls]
        if not ms:
            continue
        lines.append(f"[bold underline]{title}[/]")
        for m in ms:
            if cls == "cloud":
                counts = ", ".join(f"{v} {k}" for k, v in (m.get("counts") or {}).items()) or "no tasks"
                lines.append(f"  [bold]{escape(str(m.get('label')))}[/]  {_status_badge(m.get('status'))}  ·  {escape(counts)}")
                if m.get("error"):
                    style = "dim" if m.get("status") == "untracked" else "red"
                    lines.append(f"    [{style}]{escape(str(m['error']))}[/]")
                for t in (m.get("tasks") or [])[:6]:
                    lines.append(f"    - \\[{escape(str(t.get('state') or ''))}] {escape(str(t.get('title') or t.get('id') or ''))} [dim]{escape(str(t.get('repo') or ''))}[/]")
            else:
                host = m.get("host") or {}
                mem = host.get("memory") or {}
                mem_pct = (100 * (1 - mem["available"] / mem["total"])) if mem.get("total") else None
                os_info = f"{host.get('os', '')} {host.get('arch', '')} · {host.get('cpu_count', '?')} CPUs" if host else ""
                lines.append(f"  [bold]{escape(str(m.get('label')))}[/]  {_status_badge(m.get('status'))}  [dim]{escape(os_info)}[/]")
                if m.get("error"):
                    lines.append(f"    [red]{escape(str(m['error']))}[/]")
                if host:
                    lines.append(f"    CPU   {_bar(host.get('cpu_percent'))}")
                    lines.append(f"    RAM   {_bar(mem_pct)}  [dim]{_fmt_gib(mem.get('available'))} free / {_fmt_gib(mem.get('total'))}[/]")
                    for d in host.get("disks") or []:
                        pct = (100 * d["used"] / d["total"]) if d.get("total") else None
                        lines.append(f"    Disk  {_bar(pct)}  [dim]{escape(str(d.get('mount')))} ({_fmt_gib(d.get('free'))} free)[/]")
                    for g in host.get("gpus") or []:
                        lines.append(f"    GPU   [bold]{escape(str(g.get('name')))}[/]  [dim]{escape(str(g.get('driver') or ''))}[/]")
                ag = (m.get("herdr") or {}).get("agents") or []
                if ag:
                    lines.append(f"    herdr agents ({len(ag)}):")
                    for a in ag[:8]:
                        lines.append(f"      · {escape(str(a.get('agent')))} \\[{escape(str(a.get('status')))}] {escape(str(a.get('title') or ''))} [dim]{escape(str(a.get('cwd') or ''))}[/]")
        lines.append("")
    if data.get("herdr_error"):
        lines.append(f"[red]herdr: {escape(str(data['herdr_error']))}[/]")
    return Text.from_markup("\n".join(lines))


def render_quotas_renderables(data):
    if not data or data.get("missing"):
        return [Text.from_markup("[dim]No quota snapshot yet. Run: uv run aao collect quotas[/]")]
    accounts = list(data.get("accounts") or [])
    accounts.sort(key=lambda a: (0 if a.get("provider") == "agy" else 1))

    summary = Table(title="Next resets by provider", expand=True, border_style="dim")
    for col in ("Provider", "Plan", "Window", "Resets in", "Left", "Unused value"):
        summary.add_column(col)

    now = datetime.now(timezone.utc)
    for a in accounts:
        ws = a.get("windows") or []
        future = [w for w in ws if (_parse_iso(w.get("resets_at")) or now) > now]
        long_ws = [w for w in future if (w.get("seconds") or 0) >= 604800 or any(k in (w.get("name") or "").lower() for k in ("week", "month", "billing"))]
        picks = long_ws or sorted(future, key=lambda w: _parse_iso(w.get("resets_at")) or now)[:1]
        if not picks and ws:
            picks = [ws[0]]
        for w in picks:
            left = w.get("remaining_pct")
            left_s = f"{left}%" if left is not None else (w.get("label") or "—")
            pp = a.get("plan_price") or {}
            if pp.get("included_in"):
                val_s = f"included in {pp['included_in']}"
            elif pp.get("monthly") is not None and left is not None:
                weekly = pp["monthly"] / WEEKS_PER_MONTH
                val_s = f"≈ {_fmt_money(weekly * left / 100, pp.get('currency', 'USD'))} / {_fmt_money(weekly, pp.get('currency', 'USD'))}/wk"
            elif w.get("limit_credits"):
                rem_c = w["limit_credits"] - (w.get("used_credits") or 0)
                val_s = f"≈ {rem_c:,.0f} / {w['limit_credits']:,.0f} credits"
            else:
                val_s = "—"
            summary.add_row(
                str(a.get("provider") or ""),
                str(a.get("plan") or "—"),
                f"{w.get('scope') + ' · ' if w.get('scope') else ''}{w.get('name') or ''}",
                ("~" if w.get("reset_estimated") else "") + _countdown(w.get("resets_at")),
                left_s,
                val_s,
            )

    lines = []
    for a in accounts:
        plan = f"  [cyan]{escape(str(a['plan']))}[/]" if a.get("plan") else ""
        acct = f" · {escape(str(a['account']))}" if a.get("account") else ""
        lines.append(f"[bold]{escape(str(a.get('provider')))}[/]{plan}  {_status_badge(a.get('status'))}  [dim]{_ago(a.get('retrieved_at'))} · via {escape(str(a.get('source') or ''))}{acct}[/]")
        if a.get("error"):
            lines.append(f"  [red]{escape(str(a['error']))}[/]")
        for w in a.get("windows") or []:
            label = f"{w['scope']} · {w['name']}" if w.get("scope") else str(w.get("name") or "")
            reported = w.get("reset_text") or (f"resets in {_countdown(w.get('resets_at'))}" if w.get("resets_at") else "no reset")
            warn = " [red]⚠ runs out before reset[/]" if w.get("runs_out_before_reset") else ""
            lines.append(f"  {escape(label):32} {_bar(w.get('used_pct'))}  [dim]{escape(str(reported))}[/]{warn}")
        if a.get("balance"):
            bal = ", ".join(b.get("label") or f"{b.get('amount')} {b.get('currency')}" for b in a["balance"])
            lines.append(f"  [dim]Balance: {escape(bal)}[/]")
        lines.append("")

    errs = data.get("errors") or {}
    if errs:
        lines.append("[red]Collector errors:[/] " + "; ".join(f"{escape(k)}: {escape(str(v))}" for k, v in errs.items()))
    return [summary, Text.from_markup("\n" + "\n".join(lines))]


def render_usage_renderables(data, range_days=30):
    if not data or data.get("missing"):
        return [Text.from_markup("[dim]No usage snapshot yet. Run: uv run aao collect usage[/]")]
    cutoff = datetime.now(timezone.utc).timestamp() - (range_days - 1) * 86400
    start_day = datetime.fromtimestamp(cutoff, tz=timezone.utc).strftime("%Y-%m-%d")
    cells = [c for c in (data.get("by_day_machine_agent_model") or []) if (c.get("day") or "") >= start_day]

    tot_cost = sum(c.get("cost_usd") or 0 for c in cells)
    tot_in = sum(c.get("input") or 0 for c in cells)
    tot_cw = sum((c.get("cache_write_5m") or 0) + (c.get("cache_write_1h") or 0) for c in cells)
    tot_cr = sum(c.get("cache_read") or 0 for c in cells)
    tot_out = sum(c.get("output") or 0 for c in cells)
    tot_tok = tot_in + tot_cw + tot_cr + tot_out
    tot_credits = sum(c.get("credits") or 0 for c in cells)
    cache_hit = 100 * tot_cr / max(1, tot_in + tot_cw + tot_cr)

    header = Text.from_markup(
        f"[bold]Last {range_days} days[/]  (press [bold]d[/] to cycle 7d / 30d / 90d)\n"
        f"API-equivalent: [bold green]{_fmt_usd(tot_cost)}[/]  ·  "
        f"Tokens: [bold]{_fmt_tok(tot_tok)}[/]  ·  "
        f"Cache hit: [bold]{cache_hit:.0f}%[/]  ·  "
        f"Output: [bold]{_fmt_tok(tot_out)}[/]"
        + (f"  ·  Kiro credits: [bold]{tot_credits:,.1f}[/]" if tot_credits else "")
        + "\n"
    )

    by_model = {}
    for c in cells:
        key = (c.get("agent") or "", c.get("model") or "")
        m = by_model.setdefault(key, {"model": key[1], "agent": key[0], "requests": 0, "tokens": 0, "credits": 0.0, "cost": 0.0, "priced": True})
        m["requests"] += c.get("requests") or 0
        m["tokens"] += (c.get("input") or 0) + (c.get("cache_write_5m") or 0) + (c.get("cache_write_1h") or 0) + (c.get("cache_read") or 0) + (c.get("output") or 0)
        m["credits"] += c.get("credits") or 0
        m["cost"] += c.get("cost_usd") or 0
        if not c.get("priced"):
            m["priced"] = False

    models_tbl = Table(title="By model", expand=True, border_style="dim")
    for col, just in (("Model", "left"), ("Agent", "left"), ("Requests", "right"), ("Tokens", "right"), ("Credits", "right"), ("API-equivalent", "right")):
        models_tbl.add_column(col, justify=just)
    for m in sorted(by_model.values(), key=lambda x: (-x["cost"], -x["tokens"], -x["credits"])):
        models_tbl.add_row(
            m["model"], m["agent"], f"{m['requests']:,}",
            _fmt_tok(m["tokens"]) if m["tokens"] or not m["credits"] else "not logged",
            f"{m['credits']:,.1f}" if m["credits"] else "—",
            "—" if not m["tokens"] and m["credits"] else (_fmt_usd(m["cost"]) + ("" if m["priced"] else " + unpriced")),
        )

    sessions_tbl = Table(title="Recent sessions", expand=True, border_style="dim")
    for col, just in (("Last active", "left"), ("Machine", "left"), ("Agent", "left"), ("Project", "left"), ("Models", "left"), ("Tokens", "right"), ("Cost", "right")):
        sessions_tbl.add_column(col, justify=just)
    sessions = [s for s in (data.get("sessions") or []) if (s.get("last_ts") or "")[:10] >= start_day][:30]
    for s in sessions:
        stoks = (s.get("input") or 0) + (s.get("cache_write_5m") or 0) + (s.get("cache_write_1h") or 0) + (s.get("cache_read") or 0) + (s.get("output") or 0)
        sessions_tbl.add_row(
            _ago(s.get("last_ts")), str(s.get("machine") or ""), str(s.get("agent") or ""),
            str(s.get("project") or ""), ", ".join(s.get("models") or []),
            _fmt_tok(stoks), _fmt_usd(s.get("cost_usd")) + (" *" if s.get("unpriced_tokens") else ""),
        )
    return [header, models_tbl, Text(""), sessions_tbl]


def render_free_renderables(data):
    if not data or data.get("missing"):
        return [Text.from_markup("[dim]No free-token data yet (data/free_tokens.json).[/]")]
    tbl = Table(title=f"Free tokens · updated {_ago(data.get('updated_at'))}", expand=True, border_style="dim")
    for col in ("Provider", "Offer", "Kind", "Amount", "Agents", "Expires", "Status", "Verified"):
        tbl.add_column(col)
    sources = sorted(data.get("sources") or [], key=lambda x: (0 if x.get("status") == "active" else 1, str(x.get("provider") or "")))
    for x in sources:
        tbl.add_row(
            str(x.get("provider") or ""), str(x.get("offer") or ""), str(x.get("kind") or ""),
            str(x.get("amount") or ""), ", ".join(x.get("agent_ids") or []),
            str(x.get("expires") or "—"), str(x.get("status") or ""), str(x.get("verified_at") or ""),
        )
    return [tbl]


def render_prices_renderables(data):
    if not data or data.get("missing"):
        return [Text.from_markup("[dim]No price table yet (data/api_prices.json).[/]")]
    p = lambda v: "—" if v is None else f"${v:.3f}" if v < 1 else f"${v:.2f}"
    api_tbl = Table(title=f"API price (USD / 1M tokens · updated {data.get('updated_at')})", expand=True, border_style="dim")
    for col, just in (("Model", "left"), ("Provider", "left"), ("Input", "right"), ("Write 5m", "right"), ("Write 1h", "right"), ("Read", "right"), ("Output", "right"), ("From", "left")):
        api_tbl.add_column(col, justify=just)
    for m in data.get("models") or []:
        pr = m.get("prices") or {}
        api_tbl.add_row(
            str(m.get("model") or ""), str(m.get("provider") or ""),
            p(pr.get("input")), p(pr.get("cache_write_5m")), p(pr.get("cache_write_1h")),
            p(pr.get("cache_read")), p(pr.get("output")), str(m.get("effective_from") or ""),
        )
    out = [api_tbl]
    plans = data.get("plans") or {}
    if not plans.get("missing") and plans.get("plans"):
        plan_tbl = Table(title=f"Plan price (monthly · updated {plans.get('updated_at')})", expand=True, border_style="dim")
        for col, just in (("Vendor", "left"), ("Plan", "left"), ("Monthly", "right"), ("From", "left"), ("Verified", "left")):
            plan_tbl.add_column(col, justify=just)
        for e in plans["plans"]:
            cur = e.get("currency", "USD")
            plan_tbl.add_row(
                str(e.get("vendor") or ""), str(e.get("plan") or ""),
                _fmt_money(e.get("monthly"), cur) + ("" if cur == "USD" else f" {cur}"),
                str(e.get("effective_from") or ""), str(e.get("verified_at") or ""),
            )
        out.extend([Text(""), plan_tbl])
    return out


class DashboardTUI(App):
    """Terminal UI for the any-agent-orchestrator dashboard."""

    TITLE = "Agent Fleet Dashboard"
    CSS = """
    #status-bar { height: 1; padding: 0 1; color: $text-muted; background: $surface; }
    VerticalScroll { padding: 1 2; }
    """
    BINDINGS = [
        Binding("1", "tab('projects')", "Projects"),
        Binding("2", "tab('machines')", "Machines"),
        Binding("3", "tab('quotas')", "Quotas"),
        Binding("4", "tab('usage')", "Tokens"),
        Binding("5", "tab('free')", "Free"),
        Binding("6", "tab('prices')", "Price"),
        Binding("d", "cycle_range", "Range 7/30/90d"),
        Binding("r", "refresh_now", "Refresh"),
        Binding("t", "toggle_dark", "Theme"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, initial_tab="projects", refresh=True):
        super().__init__()
        self.initial_tab = initial_tab if initial_tab in {k for k, _ in TAB_ORDER} else "projects"
        self.refresh_enabled = refresh
        self.range_days = 30
        self._stop_event = threading.Event()

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Static("Loading…", id="status-bar")
        with TabbedContent(initial=self.initial_tab, id="tabs"):
            for key, label in TAB_ORDER:
                with TabPane(label, id=key):
                    with VerticalScroll():
                        yield Static("Loading…", id=f"view-{key}")
        yield Footer()

    def on_mount(self) -> None:
        self.reload_views()
        self.set_interval(30.0, self.reload_views)
        if self.refresh_enabled:
            threading.Thread(target=self._collector_loop, daemon=True).start()

    def on_unmount(self) -> None:
        self._stop_event.set()

    def _collector_loop(self) -> None:
        due = {name: 0.0 for name in server.INTERVALS}
        while not self._stop_event.is_set():
            now = time.time()
            for name, interval in server.INTERVALS.items():
                if now >= due[name]:
                    due[name] = now + interval
                    server.run_collector(name)
                    if not self._stop_event.is_set():
                        self.call_from_thread(self.reload_views)
            self._stop_event.wait(5.0)

    def reload_views(self) -> None:
        bundle = load_snapshot_bundle()
        self.query_one("#view-projects", Static).update(render_projects_text(bundle["projects"]))
        self.query_one("#view-machines", Static).update(render_machines_text(bundle["machines"]))
        self._update_group("#view-quotas", render_quotas_renderables(bundle["quotas"]))
        self._update_group("#view-usage", render_usage_renderables(bundle["usage"], self.range_days))
        self._update_group("#view-free", render_free_renderables(bundle["free"]))
        self._update_group("#view-prices", render_prices_renderables(bundle["prices"]))
        mode = "auto-collect on" if self.refresh_enabled else "snapshots only"
        self.query_one("#status-bar", Static).update(
            f"Updated {datetime.now().strftime('%H:%M:%S')} · {mode} · keys: 1-6 tabs, r refresh, d range ({self.range_days}d), t theme, q quit"
        )

    def _update_group(self, selector, renderables) -> None:
        from rich.console import Group
        self.query_one(selector, Static).update(Group(*renderables))

    def action_tab(self, tab_id: str) -> None:
        self.query_one("#tabs", TabbedContent).active = tab_id

    def action_cycle_range(self) -> None:
        self.range_days = {7: 30, 30: 90, 90: 7}[self.range_days]
        self.reload_views()

    def action_refresh_now(self) -> None:
        self.reload_views()
        if self.refresh_enabled:
            self.query_one("#status-bar", Static).update("Refreshing collectors in background…")
            for name in COLLECTORS:
                threading.Thread(target=self._run_one_and_reload, args=(name,), daemon=True).start()

    def _run_one_and_reload(self, name: str) -> None:
        server.run_collector(name)
        if not self._stop_event.is_set():
            self.call_from_thread(self.reload_views)

    def action_toggle_dark(self) -> None:
        self.theme = "textual-light" if self.theme == "textual-dark" else "textual-dark"


def run_tui(tab="projects", refresh=True):
    DashboardTUI(initial_tab=tab, refresh=refresh).run()
