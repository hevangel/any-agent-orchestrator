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
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (Button, Footer, Header, Input, Label, Select, SelectionList, Static, Switch, TabbedContent,
                             TabPane)

from orchestrator import fleet, server
from orchestrator.collect import COLLECTORS
from orchestrator.plan_prices import PLANS_FILE
from orchestrator.state import read_json

TAB_ORDER = [
    ("projects", "Projects"),
    ("agents", "Agents"),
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


def load_snapshot_bundle(include_live=False):
    """Load all 6 dashboard payloads from disk (and optionally live herdr agents)."""
    prices = read_json(server.API_FILES["prices"])
    if isinstance(prices, dict):
        prices = {**prices, "plans": read_json(PLANS_FILE) or {"missing": True}}
    return {
        "projects": server.projects_payload(),
        "machines": read_json(server.API_FILES["machines"]) or {"missing": True},
        "cloud": read_json(server.API_FILES["cloud"]) or {"missing": True},
        "quotas": read_json(server.API_FILES["quotas"]) or {"missing": True},
        "usage": read_json(server.API_FILES["usage"]) or {"missing": True},
        "free": read_json(server.API_FILES["free-tokens"]) or {"missing": True},
        "prices": prices or {"missing": True},
        "schedules": fleet.load_schedules(),
        "live_agents": fleet.list_agents() if include_live else {"agents": [], "errors": {}},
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
    groups = [("local", "THIS COMPUTER"), ("ssh", "SSH MACHINES"), ("cloud", "CLOUD AGENTS (AI LABS)")]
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
                herdr_tag = ""
                if cls == "ssh":
                    herdr_tag = "  [cyan]herdr[/]" if m.get("herdr_supported", True) else "  [yellow]no herdr[/]"
                lines.append(f"  [bold]{escape(str(m.get('label')))}[/]  {_status_badge(m.get('status'))}{herdr_tag}  [dim]{escape(os_info)}[/]")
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


def render_agents_renderables(live_agents=None, schedules=None, cloud=None, sort=None, descending=False, hidden=()):
    out = []
    live = live_agents or {}
    live_list = live.get("agents") or []
    from orchestrator.cloud_control import rows
    hosted = rows(cloud or {})
    live_tbl = Table(title=f"Running Agents ({len(live_list) + len(hosted)})  [l: launch, a: control]", expand=True, border_style="dim")
    columns = [key for key in fleet.AGENT_COLUMNS if key not in hidden]
    for key in columns:
        label = fleet.AGENT_COLUMNS[key]
        live_tbl.add_column(label + ((" ↓" if descending else " ↑") if sort == key else ""))
    for a in fleet.sorted_agents([*live_list, *hosted], sort, descending):
        name = Text(a.get("session") or a.get("name") or a.get("pane_id") or "")
        if a.get("url"):
            name.stylize("link " + a["url"])
        cells = (Text(" ".join(filter(None, (a.get("status"), a.get("limit_reset"))))),
                         Text(a["machine"]), name, Text(a.get("agent") or ""),
                         Text(a.get("cwd") or ""), Text(a.get("title") or ""))
        live_tbl.add_row(*(cell for key, cell in zip(fleet.AGENT_COLUMNS, cells) if key in columns))
    if not live_list and not hosted:
        live_tbl.add_row("no live agents")
    details = [f"{p['provider']}: {p.get('error') or p.get('web_read_at')}"
               for p in (cloud or {}).get("providers", []) if p.get("error") or p.get("web_read_at")]
    if details:
        live_tbl.caption = Text("Web lists: " + " | ".join(details))
    out.append(live_tbl)
    if live.get("errors"):
        out.append(Text.from_markup("[red]Live query errors:[/] " + "; ".join(f"{escape(k)}: {escape(str(v))}" for k, v in live["errors"].items())))

    sched_list = schedules or []
    sched_tbl = Table(title=f"Scheduled prompts ({len(sched_list)})  [s: manage schedules]", expand=True, border_style="dim")
    for col in ("ID", "Name", "Cadence", "Agents", "State", "Next run", "Last"):
        sched_tbl.add_column(col)
    for s in sched_list:
        cadence = fleet.schedule_cadence(s)
        if s.get("only_when_idle"):
            cadence += " · idle only"
        sched_tbl.add_row(
            str(s.get("id") or ""), str(s.get("name") or ""), cadence,
            ", ".join(f"{t.get('machine')}:{t.get('target')}" for t in s.get("targets") or []) or "—",
            "finished" if s.get("finished_at") else "active" if s.get("enabled") else "paused",
            str(s.get("next_run_at") or "—")[:16].replace("T", " "),
            str(s.get("last_status") or "never"),
        )
    if not sched_list:
        sched_tbl.add_row("—", "no scheduled prompts", "", "", "", "", "")
    out.extend([Text(""), sched_tbl])
    return out


def render_machines_renderables(data):
    return [render_machines_text(data)]


def _quota_left_text(left, label):
    if left is None:
        return Text(label)
    if left <= 0:
        return Text(label, style="bold white on #d03b3b")
    if left < 10:
        return Text(label, style="bold #0b0b0b on #eb6834")
    if left < 25:
        return Text(label, style="bold #0b0b0b on #fab219")
    return Text(label)


def _quota_left_markup(left, label):
    esc = escape(label)
    if left is None:
        return esc
    if left <= 0:
        return f"[bold white on #d03b3b] {esc} [/]"
    if left < 10:
        return f"[bold #0b0b0b on #eb6834] {esc} [/]"
    if left < 25:
        return f"[bold #0b0b0b on #fab219] {esc} [/]"
    return esc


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
        all_ws = a.get("windows") or []
        shown = [w for w in all_ws if not (a.get("provider") == "copilot" and (w.get("scope") or "").lower() == "completions")]
        if all_ws and not shown:
            continue
        future = [w for w in shown if (_parse_iso(w.get("resets_at")) or now) > now]
        long_ws = [w for w in future if (w.get("seconds") or 0) >= 604800 or any(k in (w.get("name") or "").lower() for k in ("week", "month", "billing"))]
        picks = long_ws or sorted(future, key=lambda w: _parse_iso(w.get("resets_at")) or now)[:1]
        if not picks and shown:
            picks = [shown[0]]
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
                _quota_left_text(left, f" {left_s} ") if left is not None and left < 25 else Text(left_s),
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
            left_pct = w.get("remaining_pct")
            left_tag = f"  {_quota_left_markup(left_pct, f'{left_pct}% left')}" if left_pct is not None else ""
            lines.append(f"  {escape(label):32} {_bar(w.get('used_pct'))}{left_tag}  [dim]{escape(str(reported))}[/]{warn}")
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


class _ModalBase(ModalScreen):
    CSS = """
    _ModalBase { align: center middle; }
    .modal-box { width: 84; max-height: 90%; background: $surface; border: tall $primary; padding: 1 2; }
    .modal-row { height: auto; margin-top: 1; }
    .modal-log { height: 12; border: solid $panel; padding: 0 1; overflow-y: auto; }
    """
    BINDINGS = [Binding("escape", "dismiss(None)", "Close")]


class LaunchModal(_ModalBase):
    def __init__(self, options):
        super().__init__()
        self.options = options

    def compose(self) -> ComposeResult:
        ms = [(m, m) for m in (self.options.get("machines") or ["local"])]
        ms.append(("cloud", "cloud"))
        ags = [(f"{a['id']} ({a['name']})", a["id"]) for a in (self.options.get("agents") or [])]
        self.local_agents = ags
        rps = [("(custom / none)", ""), *[(f"{r['repo']} [{r['project_id']}]", r["repo"]) for r in (self.options.get("repos") or [])]]
        accts = [("(default)", ""), ("auto (best quota)", "auto"), *[(f"{a['id']} ({a['agent']})", a["id"]) for a in (self.options.get("accounts") or [])]]
        with VerticalScroll(classes="modal-box"):
            yield Label("[bold]Launch new agent[/]")
            yield Select(ms, value="local", id="l-machine")
            yield Select(ags, value=ags[0][1] if ags else Select.BLANK, id="l-agent")
            yield Select(rps, value="", id="l-repo")
            yield Input(placeholder="Checkout cwd (optional, auto from repo)", id="l-cwd")
            yield Input(placeholder="Worktree branch (optional)", id="l-branch")
            yield Select(accts, value="", id="l-account")
            yield Input(placeholder="Issue (optional, e.g. #12)", id="l-issue")
            yield Input(placeholder="Initial prompt (optional)", id="l-prompt")
            yield Static("", id="l-msg")
            with Horizontal(classes="modal-row"):
                yield Button("Launch", variant="primary", id="l-go")
                yield Button("Close", id="l-close")

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id not in ("l-machine", "l-agent"):
            return
        cloud = self.query_one("#l-machine", Select).value == "cloud"
        agent = self.query_one("#l-agent", Select)
        if event.select.id == "l-machine":
            choices = [(x, x) for x in ("claude", "codex", "kiro", "antigravity")] if cloud else self.local_agents
            agent.set_options(choices)
            if choices:
                agent.value = choices[0][1]
            for field in ("l-cwd", "l-branch", "l-account"):
                self.query_one("#" + field).display = not cloud
        self.query_one("#l-repo").display = not cloud or agent.value in ("claude", "kiro")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "l-close":
            self.dismiss(False)
            return
        if event.button.id == "l-go":
            try:
                cloud = self.query_one("#l-machine", Select).value == "cloud"
                res = fleet.launch_agent(
                    agent=self.query_one("#l-agent", Select).value,
                    machine=self.query_one("#l-machine", Select).value or "local",
                    repo=self.query_one("#l-repo", Select).value or None if self.query_one("#l-repo").display else None,
                    cwd=None if cloud else self.query_one("#l-cwd", Input).value.strip() or None,
                    worktree_branch=None if cloud else self.query_one("#l-branch", Input).value.strip() or None,
                    account=None if cloud else self.query_one("#l-account", Select).value or None,
                    issue=self.query_one("#l-issue", Input).value.strip() or None,
                    prompt=self.query_one("#l-prompt", Input).value.strip() or None,
                )
                self.query_one("#l-msg", Static).update(f"Launched {res['agent_name']} on {res['machine']}")
            except Exception as exc:
                self.query_one("#l-msg", Static).update(f"Error: {exc}")


class AgentControlModal(_ModalBase):
    def __init__(self, live_agents):
        super().__init__()
        self.live_agents = live_agents or []

    def compose(self) -> ComposeResult:
        choices = [(f"{a.get('machine')}: {a.get('session') or a.get('name') or a.get('pane_id')} [{a.get('status')}]",
                    f"{a.get('machine')}\0{a.get('name') or a.get('pane_id')}\0{a.get('workspace_id') or ''}")
                   for a in self.live_agents]
        with VerticalScroll(classes="modal-box"):
            yield Label("[bold]Control running agents[/] [dim](toggle multiple for Send prompt)[/]")
            yield SelectionList(*[(lbl, val) for lbl, val in choices], id="c-multi")
            yield Select(choices or [("No running agents", "")], value=choices[0][1] if choices else "", id="c-target")
            yield Input(placeholder="Prompt to send (to checked agents, or selected agent)", id="c-input")
            yield Static("", id="c-log", classes="modal-log")
            yield Static("", id="c-msg")
            with Horizontal(classes="modal-row"):
                yield Button("Log / questions", id="c-read")
                yield Button("Answer", id="c-answer")
                yield Button("Auto Yes: off", id="c-auto")
                yield Button("Send prompt", variant="primary", id="c-send")
                yield Button("Stop", id="c-stop")
                yield Button("Kill", variant="error", id="c-kill")
                yield Button("Close", id="c-close")

    def on_mount(self) -> None:
        self._sync_auto_button()

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "c-target":
            self._sync_auto_button()

    def _sync_auto_button(self) -> None:
        from orchestrator import agent_questions

        btn = self.query_one("#c-auto", Button)
        m, t, _ = self._selected()
        if not t:
            btn.label = "Auto Yes: off"
            btn.disabled = True
            return
        btn.disabled = False
        on = agent_questions.is_auto_approve(t, m)
        btn.label = f"Auto Yes: {'ON' if on else 'off'}"

    def _selected(self):
        val = self.query_one("#c-target", Select).value
        if not val:
            return None, None, None
        m, t, ws = val.split("\0", 2)
        return m, t, ws or None

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "c-close":
            self.dismiss(True)
            return
        m, t, ws = self._selected()
        if not t:
            self.query_one("#c-msg", Static).update("No running agent selected.")
            return
        if bid == "c-read":
            from orchestrator import agent_questions
            res = agent_questions.inspect(t, m)
            self.question_set = (m, t, res)
            lines = [res.get("text") or res.get("error") or ""]
            for idx, q in enumerate(res.get("questions", []), 1):
                lines.append(f"{idx}. {q['prompt']}")
                lines.extend(f"   {i}: {value}" for i, value in enumerate(q['options']))
            if res.get("questions"):
                lines.append("Enter a JSON array in the prompt field, e.g. [0, 1], then press Answer.")
            self.query_one("#c-log", Static).update(Text("\n".join(lines)))
        elif bid == "c-answer":
            from orchestrator import agent_questions
            import json
            host, target, res = getattr(self, "question_set", (None, None, {}))
            msg = self.query_one("#c-msg", Static)
            if (host, target) != (m, t) or not res.get("revision"):
                msg.update("Load this agent's questions first.")
                return
            try:
                answers = json.loads(self.query_one("#c-input", Input).value)
            except ValueError:
                msg.update("Enter a JSON array of answers.")
                return
            result = agent_questions.answer(t, m, res["revision"], answers)
            self.question_set = None, None, {}
            msg.update(Text("Submitted." if result.get("ok") else result.get("error") or "Failed"))
        elif bid == "c-auto":
            from orchestrator import agent_questions

            want = not agent_questions.is_auto_approve(t, m)
            agent_questions.set_auto_approve(t, m, want)
            self._sync_auto_button()
            msg = self.query_one("#c-msg", Static)
            if want:
                checked = agent_questions.auto_approve_once(t, m)
                extra = f" Auto-clicked {checked['option']!r}." if checked.get("approved") else ""
                msg.update(f"Auto-approve Yes enabled for {m}:{t}.{extra}")
            else:
                msg.update(f"Auto-approve Yes disabled for {m}:{t}.")
        elif bid == "c-send":
            txt = self.query_one("#c-input", Input).value
            checked = self.query_one("#c-multi", SelectionList).selected
            if checked:
                targets = [{"machine": v.split("\0", 2)[0], "target": v.split("\0", 2)[1]} for v in checked]
                res = fleet.send_agents_input(targets, txt)
                self.query_one("#c-msg", Static).update(
                    f"Sent to {len(targets)} agent(s)." if res["ok"] else "Sent with errors.")
                return
            res = fleet.send_agent_input(t, txt, machine=m)
            self.query_one("#c-msg", Static).update("Sent." if res["ok"] else (res["error"] or "send failed"))
        elif bid in ("c-stop", "c-kill"):
            res = fleet.stop_agent(t, machine=m, kill=(bid == "c-kill"), workspace_id=ws)
            self.query_one("#c-msg", Static).update("Stopped." if res["ok"] else (res["error"] or "stop failed"))


class ScheduleModal(_ModalBase):
    def __init__(self, live_agents):
        super().__init__()
        self.live_agents = live_agents or []

    def compose(self) -> ComposeResult:
        choices = [(f"{a.get('machine')}: {a.get('session') or a.get('name') or a.get('pane_id')} [{a.get('status')}]",
                    f"{a.get('machine')}\0{a.get('name') or a.get('pane_id')}")
                   for a in self.live_agents]
        with VerticalScroll(classes="modal-box"):
            yield Label("[bold]Scheduled prompts[/] [dim](sent into the checked running agents; never launches one)[/]")
            yield SelectionList(*choices, id="s-agents")
            yield Input(placeholder="Prompt", id="s-prompt")
            yield Select([("One-off", "once"), ("Repeat", "repeat")], value="once", allow_blank=False, id="s-mode")
            yield Input(placeholder="After N minutes (blank for next check)", id="s-after")
            yield Input(placeholder="Or local date and time YYYY-MM-DD HH:MM", id="s-at")
            yield Input(placeholder="Every N minutes (e.g. 60)", id="s-every")
            yield Input(placeholder="Or cron in local time: min hour day month weekday (e.g. 0 9 * * 1-5)", id="s-cron")
            with Horizontal(classes="modal-row"):
                yield Switch(value=False, id="s-idle")
                yield Label("Wait until idle", id="s-idle-label")
            yield Input(placeholder="Name (optional)", id="s-name")
            yield Input(placeholder="Existing schedule ID for pause/resume/run/delete", id="s-id")
            yield Static("", id="s-msg")
            with Horizontal(classes="modal-row"):
                yield Button("Add", variant="primary", id="s-add")
                yield Button("Run now", id="s-run")
                yield Button("Pause", id="s-pause")
                yield Button("Resume", id="s-resume")
                yield Button("Delete", variant="error", id="s-del")
                yield Button("Close", id="s-close")

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "s-mode":
            once = event.value == "once"
            for ident in ("s-after", "s-at", "s-every", "s-cron"):
                self.query_one("#" + ident).display = once == (ident in ("s-after", "s-at"))
            self.query_one("#s-idle-label", Label).update("Wait until idle" if once else "Run only when idle")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "s-close":
            self.dismiss(True)
            return
        msg = self.query_one("#s-msg", Static)
        sid = self.query_one("#s-id", Input).value.strip()
        try:
            if bid == "s-add":
                once = self.query_one("#s-mode", Select).value == "once"
                idle = self.query_one("#s-idle", Switch).value
                every = self.query_one("#s-every", Input).value.strip() if not once else ""
                delay = self.query_one("#s-after", Input).value.strip() if once else ""
                checked = self.query_one("#s-agents", SelectionList).selected
                e = fleet.create_schedule(
                    prompt=self.query_one("#s-prompt", Input).value,
                    targets=[{"machine": v.split("\0", 1)[0], "target": v.split("\0", 1)[1]} for v in checked],
                    interval_minutes=int(every) if every else None,
                    one_off=once, after_minutes=int(delay) if delay else None,
                    run_at=self.query_one("#s-at", Input).value.strip() if once else None,
                    cron=self.query_one("#s-cron", Input).value.strip() if not once else None,
                    wait_for_idle=once and idle, only_when_idle=not once and idle,
                    name=self.query_one("#s-name", Input).value.strip() or None,
                )
                msg.update(f"Created {e['id']}")
            elif bid == "s-run":
                res = fleet.run_schedule_now(sid)
                msg.update("Ran." if res["ok"] else res["error"])
            elif bid in ("s-pause", "s-resume"):
                fleet.set_schedule_enabled(sid, bid == "s-resume")
                msg.update(f"{sid} updated.")
            elif bid == "s-del":
                fleet.delete_schedule(sid)
                msg.update(f"Deleted {sid}.")
        except Exception as exc:
            msg.update(f"Error: {exc}")


class CloudOpenModal(_ModalBase):
    def __init__(self, cloud):
        super().__init__()
        self.cloud = cloud or {}

    def compose(self) -> ComposeResult:
        choices = []
        for provider in self.cloud.get("providers") or []:
            for task in provider.get("tasks") or []:
                label = f"{provider.get('provider')}: {task.get('title') or task.get('id')}"
                value = "\0".join([
                    str(provider.get("provider") or ""),
                    str(task.get("id") or ""),
                    str(task.get("title") or ""),
                    str(task.get("url") or ""),
                ])
                choices.append((label, value))
        with VerticalScroll(classes="modal-box"):
            yield Label("[bold]Open cloud session in herdr[/] [dim](workspace aao-cloud-agents)[/]")
            yield Select(choices or [("No cloud sessions in the snapshot", "")],
                         value=choices[0][1] if choices else "", id="o-session")
            yield Static("", id="o-msg")
            with Horizontal(classes="modal-row"):
                yield Button("Open in herdr", variant="primary", id="o-go")
                yield Button("Close", id="o-close")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "o-close":
            self.dismiss(False)
            return
        if event.button.id != "o-go":
            return
        raw = self.query_one("#o-session", Select).value
        if not raw:
            self.query_one("#o-msg", Static).update("No cloud session selected.")
            return
        provider, session_id, title, url = (raw.split("\0", 3) + ["", "", "", ""])[:4]
        try:
            res = fleet.open_cloud_session(provider, session_id, title=title or None, url=url or None)
            if res.get("reused"):
                self.query_one("#o-msg", Static).update(
                    f"Already open in {res['workspace']} as {res.get('agent_name') or res.get('pane_id')}")
            else:
                self.query_one("#o-msg", Static).update(f"Opened in {res['workspace']}: {res['command']}")
        except Exception as exc:
            self.query_one("#o-msg", Static).update(f"Error: {exc}")


class DashboardTUI(App):
    """Terminal UI for the any-agent-orchestrator dashboard."""

    TITLE = "AAO · Agent fleet"
    CSS = """
    #status-bar { height: 1; padding: 0 1; color: $text-muted; background: $surface; }
    VerticalScroll { padding: 1 2; }
    """
    BINDINGS = [
        Binding("1", "tab('projects')", "Projects"),
        Binding("2", "tab('agents')", "Agents"),
        Binding("3", "tab('machines')", "Machines"),
        Binding("4", "tab('quotas')", "Quotas"),
        Binding("5", "tab('usage')", "Tokens"),
        Binding("6", "tab('free')", "Free"),
        Binding("7", "tab('prices')", "Price"),
        Binding("l", "launch_modal", "Launch"),
        Binding("a", "agent_control_modal", "Agents"),
        Binding("s", "schedule_modal", "Schedules"),
        Binding("f", "sort_agents", "Sort agents"),
        Binding("h", "toggle_column", "Hide/show sorted column"),
        Binding("v", "reverse_agents", "Reverse sort"),
        Binding("d", "cycle_range", "Range 7/30/90d"),
        Binding("r", "refresh_now", "Refresh"),
        Binding("c", "read_cloud_web", "Read cloud (web)"),
        Binding("o", "cloud_open_modal", "Open cloud"),
        Binding("t", "toggle_dark", "Theme"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, initial_tab="projects", refresh=True):
        super().__init__()
        self.initial_tab = initial_tab if initial_tab in {k for k, _ in TAB_ORDER} else "projects"
        self.refresh_enabled = refresh
        self.agent_sort = None
        self.hidden_columns = set()
        self.agent_desc = False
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
        next_sched = 0.0
        while not self._stop_event.is_set():
            now = time.time()
            for name, interval in server.INTERVALS.items():
                if now >= due[name]:
                    due[name] = now + interval
                    server.run_collector(name)
                    if not self._stop_event.is_set():
                        self.call_from_thread(self.reload_views)
            if now >= next_sched:
                next_sched = now + server.SCHEDULE_TICK_SECONDS
                try:
                    fleet.tick_schedules()
                except Exception:
                    pass
            self._stop_event.wait(5.0)

    def reload_views(self, include_live=True) -> None:
        bundle = load_snapshot_bundle(include_live=include_live)
        self.query_one("#view-projects", Static).update(render_projects_text(bundle["projects"]))
        self._update_group("#view-agents", render_agents_renderables(bundle.get("live_agents"), bundle.get("schedules"), bundle.get("cloud"), self.agent_sort, self.agent_desc, self.hidden_columns))
        self._update_group("#view-machines", render_machines_renderables(bundle["machines"]))
        self._update_group("#view-quotas", render_quotas_renderables(bundle["quotas"]))
        self._update_group("#view-usage", render_usage_renderables(bundle["usage"], self.range_days))
        self._update_group("#view-free", render_free_renderables(bundle["free"]))
        self._update_group("#view-prices", render_prices_renderables(bundle["prices"]))
        mode = "auto-collect on" if self.refresh_enabled else "snapshots only"
        self.query_one("#status-bar", Static).update(
            f"Updated {datetime.now().strftime('%H:%M:%S')} · {mode} · keys: 1-7 tabs, l launch, a agents, s schedules, o open cloud, r refresh, d range ({self.range_days}d), t theme, q quit"
        )

    def _update_group(self, selector, renderables) -> None:
        from rich.console import Group
        self.query_one(selector, Static).update(Group(*renderables))

    def action_tab(self, tab_id: str) -> None:
        self.query_one("#tabs", TabbedContent).active = tab_id

    def action_sort_agents(self):
        columns = [None, *fleet.AGENT_COLUMNS]
        self.agent_sort = columns[(columns.index(self.agent_sort) + 1) % len(columns)]
        self.agent_desc = False
        self.reload_views()

    def action_toggle_column(self):
        key = self.agent_sort
        if not key:
            self.hidden_columns.clear()
        elif key in self.hidden_columns or len(self.hidden_columns) < len(fleet.AGENT_COLUMNS) - 1:
            self.hidden_columns.symmetric_difference_update({key})
        self.reload_views()

    def action_reverse_agents(self):
        self.agent_sort = self.agent_sort or "status"
        self.agent_desc = not self.agent_desc
        self.reload_views()

    def action_launch_modal(self) -> None:
        self.push_screen(LaunchModal(fleet.launch_options()), lambda _: self.reload_views())

    def action_agent_control_modal(self) -> None:
        self.push_screen(AgentControlModal(fleet.running_agents().get("agents")), lambda _: self.reload_views())

    def action_schedule_modal(self) -> None:
        self.push_screen(ScheduleModal(fleet.running_agents().get("agents")), lambda _: self.reload_views())

    def action_cloud_open_modal(self) -> None:
        bundle = load_snapshot_bundle(include_live=False)
        self.push_screen(CloudOpenModal(bundle.get("cloud")), lambda _: self.reload_views())

    def action_cycle_range(self) -> None:
        self.range_days = {7: 30, 30: 90, 90: 7}[self.range_days]
        self.reload_views(include_live=False)

    def action_refresh_now(self) -> None:
        self.reload_views(include_live=True)
        if self.refresh_enabled:
            active = self.query_one("#tabs", TabbedContent).active
            collector = {"machines": "machines", "agents": "cloud", "quotas": "quotas", "usage": "usage"}.get(active)
            if collector:
                self.query_one("#status-bar", Static).update(f"Refreshing {collector} collector in background…")
                threading.Thread(target=self._run_one_and_reload, args=(collector,), daemon=True).start()

    def action_read_cloud_web(self) -> None:
        """Read cloud lists headlessly or through temporary background tabs."""
        self.query_one("#status-bar", Static).update("Reading Codex, Claude and Antigravity in the background...")
        threading.Thread(target=self._read_cloud_web, daemon=True).start()

    def _read_cloud_web(self) -> None:
        from orchestrator import machines

        notes = []
        for label, refresh in (("Codex", machines.refresh_codex_cloud), ("Claude Code", machines.refresh_claude_cloud),
                               ("Antigravity", machines.refresh_antigravity_cloud)):
            try:
                res = refresh()
            except Exception as exc:  # a browser failure must not kill the TUI
                res = {"ok": False, "error": str(exc)}
            notes.append(f"{label}: {len(res['tasks'])} cloud" if res.get("ok") else f"{label}: {res.get('error')}")
        server.run_collector("cloud", blocking=True)
        if not self._stop_event.is_set():
            self.call_from_thread(self.query_one("#status-bar", Static).update, " · ".join(notes))
            self.call_from_thread(self.reload_views)

    def _run_one_and_reload(self, name: str) -> None:
        server.run_collector(name)
        if not self._stop_event.is_set():
            self.call_from_thread(self.reload_views)

    def action_toggle_dark(self) -> None:
        self.theme = "textual-light" if self.theme == "textual-dark" else "textual-dark"


def run_tui(tab="projects", refresh=True):
    DashboardTUI(initial_tab=tab, refresh=refresh).run()
