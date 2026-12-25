"""`aao` command line."""

import argparse
import json
import sys
from pathlib import Path
from uuid import uuid4

from orchestrator import free_tokens, pricing
from orchestrator.collect import COLLECTORS
from orchestrator.media_references import (
    AUDIO_IMAGE_REFERENCE_LIMITS, IMAGE_FILES, MUSE_WEB_REFERENCE_LIMIT, VIDEO_REFERENCE_LIMITS,
    validate_image_reference, validate_muse_media_file,
)
from orchestrator.state import DATA_DIR, ROOT, read_json


def _print(data, as_json):
    if as_json:
        print(json.dumps(data, indent=1))
        return True
    return False


def cmd_collect(args):
    if getattr(args, "web", False):
        from orchestrator import machines

        if args.what != "cloud":
            raise SystemExit("--web requires collect cloud")
        result = machines.refresh_cloud_web()
        if not result["ok"]:
            print(result["error"], file=sys.stderr)
    for name in (COLLECTORS if args.what == "all" else [args.what]):
        print(f"collecting {name} ...", file=sys.stderr)
        data = COLLECTORS[name]()
        if not _print(data, args.json):
            if name == "machines":
                for m in data["machines"]:
                    host = m.get("host") or {}
                    mem = host.get("memory") or {}
                    extra = (f"cpu {host.get('cpu_percent')}%  ram free {round((mem.get('available') or 0) / 2**30, 1)} GiB"
                             if host else f"tasks {m.get('counts')}")
                    for g in host.get("gpus") or []:
                        load = f" {g['util_percent']:.0f}%" if g.get("util_percent") is not None else ""
                        vram = (f" vram {round(g['memory_used'] / 2**30, 1)}/{round(g['memory_total'] / 2**30, 1)} GiB"
                                if g.get("memory_total") and g.get("memory_used") is not None else "")
                        extra += f"  gpu {g['name']}{load}{vram}"
                    print(f"  {m['class']:5} {m['label']:24} {m['status']:12} {extra}  {m.get('error') or ''}")
            elif name == "cloud":
                for p in data["providers"]:
                    print(f"  {p['label']:22} {p['status']:12} {len(p['tasks'])} session(s)  {p.get('web_read_at') or ''}  {p.get('error') or ''}")
                    for t in p["tasks"]:
                        print(f"      {t['state']:12} {t.get('limit_reset') or ''} {(t['title'] or t['id'] or '')[:60]}")
            elif name == "quotas":
                for a in data["accounts"]:
                    print(f"  {a['provider']:10} {a.get('plan') or '':10} [{a['source']}]")
                    for w in a["windows"]:
                        print(f"  {'':10} {(w['scope'] + ' ') if w.get('scope') else ''}{w['name']:14} "
                              f"{_quota_pct_text(w['remaining_pct'])}  {_reset_label(w)}")
                for tool, err in data["errors"].items():
                    print(f"  ! {tool}: {err}")
            elif name == "usage":
                total = sum(c["cost_usd"] for c in data["by_day_machine_agent_model"])
                print(f"  {len(data['sessions'])} sessions since {data['since']}, API-equivalent ${total:,.2f}")
                for model, tokens in data["unpriced_models"].items():
                    print(f"  unpriced: {model} ({tokens:,} tokens)")
                for machine, err in data["errors"].items():
                    print(f"  ! {machine}: {err}")


def cmd_serve(args):
    from orchestrator.server import serve
    serve(args.host, args.port, refresh=not args.no_refresh)


def cmd_tui(args):
    from orchestrator.tui import run_tui
    run_tui(tab=args.tab, refresh=not args.no_refresh)


def cmd_agents(args):
    from orchestrator import fleet

    if args.op in ("questions", "answer"):
        from orchestrator import agent_questions

        if args.op == "questions":
            result = agent_questions.inspect(args.target, args.machine)
            result["auto_approve"] = agent_questions.is_auto_approve(args.target, args.machine)
        else:
            result = agent_questions.answer(args.target, args.machine, args.revision, args.answers)
        print(json.dumps(result, indent=2))
        return 0 if result.get("ok") else 1
    if args.op == "auto-approve":
        from orchestrator import agent_questions

        if args.on or args.off:
            result = agent_questions.set_auto_approve(args.target, args.machine, bool(args.on))
            if args.on and args.check:
                result["check"] = agent_questions.auto_approve_once(args.target, args.machine)
        elif args.check:
            result = agent_questions.auto_approve_once(args.target, args.machine)
        else:
            enabled = agent_questions.is_auto_approve(args.target, args.machine)
            result = {"ok": True, "machine": args.machine or "local", "target": args.target, "enabled": enabled}
        if args.json:
            print(json.dumps(result, indent=2))
            return 0 if result.get("ok") else 1
        if args.check and not (args.on or args.off):
            if result.get("approved"):
                print(f"auto-approved {args.machine}:{args.target} ({result.get('option')})")
            elif result.get("ok"):
                print(f"no action for {args.machine}:{args.target}: {result.get('reason')}")
            else:
                print(f"error: {result.get('error')}", file=sys.stderr)
        else:
            state = "on" if result.get("enabled") else "off"
            print(f"auto-approve {args.machine}:{args.target}: {state}")
        return 0 if result.get("ok") else 1
    if args.op == "console":
        from orchestrator import cloud_control

        cloud_control.split_target(args.target)
        print("Cloud session", args.target, "  /log to reload, /quit to close")
        command = "/log"
        while command != "/quit":
            if command:
                result = (fleet.read_agent_log(args.target, machine="cloud") if command == "/log"
                          else fleet.send_agent_input(args.target, command, machine="cloud"))
                print(result.get("text") or result.get("error") or "Sent")
            try:
                command = input("Prompt> ").strip()
            except (EOFError, KeyboardInterrupt):
                break
        return 0
    if args.op == "list":
        from orchestrator import agent_questions

        auto = agent_questions.list_auto_approve()
        res = fleet.running_agents(machine=args.machine)
        res["agents"] = fleet.sorted_agents(res["agents"], args.sort, args.desc)
        for a in res["agents"]:
            target = a.get("name") or a.get("pane_id") or ""
            a["auto_approve"] = bool(auto.get(agent_questions.pref_key(a.get("machine"), target), False))
        if args.json:
            print(json.dumps(res, indent=2))
            return 0
        for a in res["agents"]:
            status = a.get("status") or ""
            name = a.get("session") or a.get("name") or a.get("pane_id") or "-"
            extra = f"  {a['name']}  {a.get('url') or ''}" if a["machine"] == "cloud" else ""
            auto_tag = "  [auto]" if a.get("auto_approve") else ""
            cells = {"status": f"{status:12}", "machine": f"{a['machine']:12}", "name": f"{name:20}",
                     "agent": f"{a.get('agent') or '-':12}", "cwd": a.get("cwd") or "", "title": a.get("title") or ""}
            print(" ".join(value for key, value in cells.items() if key not in args.hide)
                  + ("" if "status" in args.hide else "  " + (a.get("limit_reset") or ""))
                  + ("" if "name" in args.hide else extra)
                  + auto_tag)
        for m, err in res["errors"].items():
            print(f"! {m}: {err}", file=sys.stderr)
        return 0
    if args.op == "read":
        res = fleet.read_agent_log(args.target, machine=args.machine, lines=args.lines, source=args.source)
        if args.json:
            print(json.dumps(res, indent=2))
        elif res["ok"]:
            print(res["text"])
        else:
            print(res["error"] or "read failed", file=sys.stderr)
        return 0 if res["ok"] else 1
    if args.op == "send":
        raw_targets = [t.strip() for t in args.target.split(",") if t.strip()] + list(args.also or [])
        if len(raw_targets) == 1 and (args.machine == "cloud" or ":" not in raw_targets[0]):
            res = fleet.send_agent_input(raw_targets[0], args.text, machine=args.machine, keys=args.keys)
            if args.json:
                print(json.dumps(res, indent=2))
            elif not res["ok"]:
                print(res["error"] or "send failed", file=sys.stderr)
            return 0 if res["ok"] else 1
        targets = [
            ({"machine": "cloud", "target": t} if args.machine == "cloud" else
             {"machine": t.partition(":")[0], "target": t.partition(":")[2]} if ":" in t
             else {"machine": args.machine, "target": t})
            for t in raw_targets
        ]
        res = fleet.send_agents_input(targets, args.text, keys=args.keys)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            for r in res["results"]:
                if not r["ok"]:
                    print(f"! {r['machine']}:{r['target']}: {r['error']}", file=sys.stderr)
        return 0 if res["ok"] else 1
    if args.op == "stop":
        res = fleet.stop_agent(args.target, machine=args.machine, kill=args.kill, workspace_id=args.workspace)
        if args.json:
            print(json.dumps(res, indent=2))
        elif not res["ok"]:
            print(res["error"] or "stop failed", file=sys.stderr)
        return 0 if res["ok"] else 1
    if args.op == "launch":
        try:
            res = fleet.launch_agent(
                agent=args.agent, machine=args.machine, cwd=args.cwd, repo=args.repo,
                worktree_branch=args.branch, account=args.account, prompt=args.prompt,
                issue=args.issue, permission=args.permission, model=args.model, name=args.name,
            )
        except (ValueError, RuntimeError) as exc:
            if args.json:
                print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
            else:
                print(str(exc), file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(f"launched {res['agent_name']} on {res['machine']} ({res['cwd'] or 'default dir'})")
        return 0
    if args.op == "open-cloud":
        try:
            res = fleet.open_cloud_session(args.provider, args.id or "", title=args.title, url=args.url)
        except (ValueError, RuntimeError) as exc:
            if args.json:
                print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
            else:
                print(str(exc), file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(res, indent=2))
        elif res.get("reused"):
            print(f"already open in herdr workspace {res['workspace']} as {res.get('agent_name') or res.get('pane_id')}")
        else:
            print(f"opened in herdr workspace {res['workspace']}: {res['command']}")
        return 0
    return 1


def cmd_schedules(args):
    from orchestrator import fleet

    if args.op == "list":
        rows = fleet.load_schedules()
        if args.json:
            print(json.dumps({"schedules": rows}, indent=2))
            return 0
        for s in rows:
            cadence = fleet.schedule_cadence(s)
            state = "finished" if s.get("finished_at") else "active" if s.get("enabled") else "paused"
            idle = " idle-only" if s.get("only_when_idle") else ""
            to = ",".join(f"{t['machine']}:{t['target']}" for t in s.get("targets") or []) or "(launch: unsupported)"
            print(f"{s['id']}  {state:6}  {cadence:18}{idle}  {to}  next={s.get('next_run_at') or '-'}  {s['name']}")
        return 0
    if args.op == "add":
        try:
            entry = fleet.create_schedule(
                prompt=args.prompt, targets=args.to, interval_minutes=args.every, cron=args.cron,
                only_when_idle=args.only_when_idle, name=args.name, after_minutes=args.after,
                run_at=args.at, wait_for_idle=args.wait_for_idle,
            )
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps({"ok": True, "schedule": entry}, indent=2))
        else:
            print(f"created {entry['id']} ({entry['name']}) next={entry['next_run_at']}")
        return 0
    if args.op in ("pause", "resume"):
        try:
            entry = fleet.set_schedule_enabled(args.id, enabled=(args.op == "resume"))
        except (KeyError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(json.dumps({"ok": True, "schedule": entry}, indent=2) if args.json else f"{entry['id']}: {'active' if entry['enabled'] else 'paused'}")
        return 0
    if args.op == "run":
        try:
            res = fleet.run_schedule_now(args.id)
        except (KeyError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(json.dumps(res, indent=2) if args.json else
              (res["schedule"]["last_status"] if res["ok"] else res["error"]))
        return 0 if res["ok"] else 1
    if args.op == "delete":
        try:
            fleet.delete_schedule(args.id)
        except (KeyError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(json.dumps({"ok": True}) if args.json else f"deleted {args.id}")
        return 0
    if args.op == "tick":
        try:
            ran = fleet.tick_schedules()
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(json.dumps({"ran": ran}, indent=2) if args.json else f"ran {len(ran)} schedule(s)")
        return 0
    return 1


def _plan_prices(args):
    """`aao prices plans update|validate|list`: subscription plan prices in data/plan_prices.json."""
    from orchestrator import plan_prices, plan_update

    sub = args.model or "list"
    if sub == "update":
        report = plan_update.update(vendors=args.provider, dry_run=args.dry_run)
        for source, count in report["parsed"].items():
            print(f"  {source}: {count} plans parsed")
        for kind, vendor, plan, eff, old, new in report["changes"]:
            print(f"  {kind:12} {vendor:8} {plan:18} from {eff}: {old or 'none'} -> {new}")
        for source, err in report["errors"].items():
            print(f"  ! {source}: {err}")
        print("dry run: nothing written" if args.dry_run else
              f"{len(report['changes'])} change(s) written to {plan_prices.PLANS_FILE.name}")
        return 1 if report["errors"] else 0
    table = plan_prices.load()
    if sub == "validate":
        errors = plan_prices.validate(table)
        print("\n".join(errors) or "plan_prices.json OK")
        return 1 if errors else 0
    if sub == "list":
        for e in table.get("plans", []):
            print(f"  {e['vendor']:8} {e['plan']:18} {e['monthly']:>8g} {e['currency']}  from {e['effective_from']}  verified {e['verified_at']}")
        return 0
    print("Use aao prices plans update|validate|list", file=sys.stderr)
    return 1


def cmd_prices(args):
    if args.action == "plans":
        return _plan_prices(args)
    if args.action == "update":
        from orchestrator import price_update

        report = price_update.update(providers=args.provider, dry_run=args.dry_run)
        for provider, count in report["parsed"].items():
            print(f"  {provider}: {count} models parsed")
        for kind, model, eff, old, new in report["changes"]:
            fmt = lambda p: "/".join("-" if p.get(k) is None else f"{p[k]:g}" for k in pricing.BUCKETS) if p else "none"  # noqa: E731
            print(f"  {kind:12} {model:32} from {eff}: {fmt(old)} -> {fmt(new)}")
        for provider, err in report["errors"].items():
            print(f"  ! {provider}: {err}")
        print("dry run: nothing written" if args.dry_run else f"{len(report['changes'])} change(s) written to {pricing.PRICES_FILE.name}")
        return 1 if report["errors"] else 0
    if args.action == "sync":
        print(f"LiteLLM snapshot: {pricing.sync_litellm()} models")
    elif args.action == "validate":
        errors = pricing.validate_table(read_json(pricing.PRICES_FILE, {}))
        print("\n".join(errors) or "api_prices.json OK")
        return 1 if errors else 0
    elif args.action == "lookup":
        print(json.dumps(pricing.PriceBook().lookup(args.model), indent=1))


FLOW_MEDIA_OPTIONS = ("project", "model", "resolution", "quality", "duration", "count",
                      "characters", "start_frame", "end_frame", "aspect")
FLOW_MUSIC_OPTIONS = ("lyrics", "style", "length", "instrumental", "song")


def _media_reference_options(kind, target, paths):
    # Video targets, Flow/Gemini/Muse image, and Muse audio take image references.
    if target == "muse" and kind in ("image", "video", "audio"):
        limits = {"muse": MUSE_WEB_REFERENCE_LIMIT}
    else:
        limits = (VIDEO_REFERENCE_LIMITS if kind == "video" else AUDIO_IMAGE_REFERENCE_LIMITS if kind == "audio"
                  else {"flow": VIDEO_REFERENCE_LIMITS["flow"], "gemini": 4} if kind == "image" else {})
    if target not in limits:
        raise ValueError("--reference applies to web video, web image flow/gemini/muse and web audio muse")
    limit = limits[target]
    if len(paths) > limit:
        count = "one image reference" if limit == 1 else f"up to {limit} image references"
        raise ValueError(f"web {kind} {target} accepts {count}")
    references = []
    for name in paths:
        path = Path(name).expanduser().absolute()
        if not path.is_file():
            raise ValueError(f"Reference image file not found: {path}")
        try:
            with path.open("rb") as image:
                validate_image_reference(IMAGE_FILES.get(path.suffix.lower()), image.read(12), path.stat().st_size)
        except ValueError as exc:
            raise ValueError(f"{path.name}: {exc}") from exc
        references.append(path)
    return {"image": references[0]} if target == "grok" else {"references": references}


def _muse_file_options(paths):
    files = []
    for name in paths:
        path = Path(name).expanduser().absolute()
        if not path.is_file():
            raise ValueError(f"Muse input file not found: {path}")
        try:
            validate_muse_media_file(path.suffix.lower(), path.stat().st_size)
        except ValueError as exc:
            raise ValueError(f"{path.name}: {exc}") from exc
        files.append(path)
    return {"files": files}


def _web_media(args):
    from orchestrator import (
        web_chatgpt_image, web_flow, web_flow_music, web_gemini_image, web_gemini_video, web_grok, web_muse, web_muse_video,
    )

    target, kind = args.target, args.action
    audio_drivers = {"flow-music": web_flow_music.generate, "grok": web_grok.generate_audio,
                     "muse": web_muse.generate_audio}
    allowed = {"image": ("chatgpt", "flow", "gemini", "grok", "muse"), "video": VIDEO_REFERENCE_LIMITS,
               "audio": audio_drivers}
    try:
        if args.all or target not in allowed[kind]:
            raise ValueError(f"web {kind} needs one target: {', '.join(allowed[kind])}")
        flow_options = {name: getattr(args, name) for name in FLOW_MEDIA_OPTIONS if getattr(args, name) is not None}
        if "aspect" in flow_options:
            flow_options["aspect_ratio"] = flow_options.pop("aspect")
        muse_options = {}
        if target == "muse" and "aspect_ratio" in flow_options and kind in ("image", "video"):
            muse_options["aspect_ratio"] = flow_options.pop("aspect_ratio")
        gemini_options = {}
        if target == "gemini" and kind == "image":
            if "aspect_ratio" in flow_options:
                gemini_options["aspect_ratio"] = flow_options.pop("aspect_ratio")
            if args.chat:
                gemini_options["chat"] = args.chat
        if flow_options and target != "flow":
            raise ValueError("These generation settings apply to web image or video flow")
        music_options = {name: getattr(args, name) for name in FLOW_MUSIC_OPTIONS if getattr(args, name) is not None}
        if music_options and target != "flow-music":
            raise ValueError("These song settings apply to web audio flow-music")
        voice = getattr(args, "voice", None)
        if voice and not (target == "muse" and kind == "audio"):
            raise ValueError("--voice applies to web audio muse")
        if voice:
            muse_options["voice"] = voice
            muse_options["tts"] = True
        if any((args.repo, args.mode, args.expect)) or (args.chat and not (target == "gemini" and kind == "image")) or (args.file and target != "muse"):
            raise ValueError("Chat options apply to web ask. Use --reference for supported media targets")
        prompt = (args.prompt or "").strip()
        if not prompt:
            raise ValueError(f"web {kind} requires --prompt")
        timeout = 720 if args.timeout is None else args.timeout
        if timeout <= 0:
            raise ValueError("--timeout must be positive")
        reference_options = _media_reference_options(kind, target, args.reference) if args.reference else {}
        file_options = _muse_file_options(args.file) if args.file else {}
        directory = Path(args.out).expanduser().resolve() / f"{target}-{kind}-{uuid4().hex[:12]}"
        directory.mkdir(parents=True, exist_ok=False)
        if kind == "audio":
            result = audio_drivers[target](prompt, directory, timeout_s=timeout,
                                           **reference_options, **file_options, **music_options, **muse_options)
        elif target == "flow":
            result = web_flow.generate(kind, prompt, directory, timeout_s=timeout, **reference_options, **flow_options)
        elif target == "grok":
            driver = web_grok.generate_image if kind == "image" else web_grok.generate_video
            result = driver(prompt, download_dir=directory, timeout_s=timeout, **reference_options)
        elif target == "muse" and kind == "image":
            result = web_muse.generate_image(prompt, directory, timeout_s=timeout,
                                             **reference_options, **file_options, **muse_options)
        elif target == "muse":
            result = web_muse_video.generate(prompt, directory, timeout_s=timeout,
                                             **reference_options, **file_options, **muse_options)
        else:
            if target == "gemini":
                driver = web_gemini_image if kind == "image" else web_gemini_video
            else:
                driver = web_chatgpt_image
            result = driver.generate(prompt, directory, timeout_s=timeout, **reference_options, **gemini_options)
    except (OSError, ValueError) as exc:
        result = {"ok": False, "error": str(exc)}

    files = result.get("files") or ([result["path"]] if result.get("path") else [])
    result = {**result, "target": target, "kind": kind, "files": files}
    if not _print(result, args.json):
        for path in files:
            print(path)
        if not result.get("ok"):
            print(result.get("reason") or result.get("error") or "Web generation failed", file=sys.stderr)
            url = result.get("url") or result.get("conversation_url")
            if url:
                print(url, file=sys.stderr)
    return 0 if result.get("ok") else 1


def _web_quota(args):
    """`aao web quota muse|flow|gemini`: the signed-in account's usage, read from the site's own usage panel."""
    from orchestrator.quotas import WEB_READERS

    if args.target not in WEB_READERS or args.all:
        print(f"Use aao web quota {'|'.join(WEB_READERS)}", file=sys.stderr)
        return 1
    import importlib

    module, read, _ = WEB_READERS[args.target]
    row = getattr(importlib.import_module(module), read)(**({} if args.timeout is None else {"timeout_s": args.timeout}))
    if args.json:
        _print(row, True)
        return 0 if row["status"] == "live" else 1
    print(f"  {args.target:16} {'OK ' if row['status'] == 'live' else 'NO '} {row.get('plan') or ''}")
    for w in row["windows"]:
        reset = _reset_label(w)
        counts = f"  {w['remaining']:,} of {w['limit']:,} left" if w.get("limit") else ""
        used = f"{w['used_pct']:5.1f}% used" if w.get("used_pct") is not None else f"{'':5}  -   "
        print(f"  {'':16} {w['name']:18} {used}  {w.get('label') or ''}{counts}  resets: {reset}")
    if row.get("error"):
        print(row["error"], file=sys.stderr)
    return 0 if row["status"] == "live" else 1


def _quota_pct_text(pct):
    text = f"{pct}% left"
    if pct is None or not sys.stdout.isatty() or os.environ.get("NO_COLOR"):
        return text
    if pct <= 0:
        return f"\033[1;38;2;255;255;255;48;2;208;59;59m {text} \033[0m"
    if pct < 10:
        return f"\033[1;38;2;11;11;11;48;2;235;104;52m {text} \033[0m"
    if pct < 25:
        return f"\033[1;38;2;11;11;11;48;2;250;178;25m {text} \033[0m"
    return text


def _reset_label(window):
    """Reset moment in this machine's local time, with the countdown; ~ marks a date-only estimate."""
    stamp = window.get("resets_at")
    if not stamp:
        return window.get("reset_text") or "no reset time"
    from datetime import datetime, timezone

    at = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    left = (at - datetime.now(timezone.utc)).total_seconds()
    approx = "~" if window.get("reset_estimated") else ""
    when = at.astimezone().strftime("%Y-%m-%d" if approx else "%Y-%m-%d %H:%M")
    if left <= 0:
        return f"resetting (due {when})"
    d, h, m = int(left // 86400), int(left % 86400 // 3600), int(left % 3600 // 60)
    return f"resets {when} (in {approx}{f'{d}d {h}h' if d else f'{h}h {m}m'})"


def _web_library(args):
    """`aao web library|download gemini|muse`: list or download items from Gemini or Muse Library."""
    from orchestrator import web_gemini_library, web_muse

    if args.target not in ("gemini", "muse") or (args.action == "library" and args.all):
        print(f"Use aao web {args.action} gemini|muse", file=sys.stderr)
        return 1
    driver = web_gemini_library if args.target == "gemini" else web_muse
    label = "Gemini" if args.target == "gemini" else "Muse"
    try:
        if args.action == "library":
            result = driver.list_library(
                kind=args.type,
                limit=args.limit,
                **({} if args.timeout is None else {"timeout_s": args.timeout}),
            )
        else:
            result = driver.download_library(
                args.out,
                items=args.item or (),
                download_all=args.all,
                limit=args.limit,
                **({} if args.timeout is None else {"timeout_s": args.timeout}),
            )
    except ValueError as exc:
        result = {"ok": False, "target": args.target, "reason": str(exc)}

    if args.json:
        _print(result, True)
        return 0 if result.get("ok") else 1
    if not result.get("ok"):
        print(result.get("reason") or result.get("error") or f"{label} {args.action} failed", file=sys.stderr)
        return 1
    if args.action == "library":
        documents = result.get("documents") or []
        media = result.get("media") or []
        if not documents and not media:
            print(f"No items in {label} Library")
            return 0
        if documents:
            print(f"Documents ({len(documents)}):")
            for item in documents:
                date = f"  [{item['date']}]" if item.get("date") else ""
                extra = f"  {item['url']}" if item.get("url") else ""
                print(f"  {item['index']:3d}. {item['title']}{date}{extra}")
        if media:
            print(f"Media ({len(media)}):")
            for item in media:
                print(f"  {item['index']:3d}. [{item['kind']}] {item['title']}")
        return 0

    for path in result.get("files") or []:
        print(path)
    return 0


def _web_style(args):
    """`aao web style gemini [list|get|add|edit|delete]`: manage Gemini Nano Banana 3 custom styles."""
    from orchestrator import web_gemini_styles

    if args.target != "gemini" or args.all:
        print("Use aao web style gemini [list|get|add|edit|delete]", file=sys.stderr)
        return 1
    op = (args.op or "list").strip().lower()
    if op not in ("list", "get", "add", "edit", "delete"):
        print("style operation must be list, get, add, edit, or delete", file=sys.stderr)
        return 1
    style_ref = args.style_target or args.style
    timeout_kw = {} if args.timeout is None else {"timeout_s": args.timeout}
    try:
        if op == "list":
            result = web_gemini_styles.list_styles(**timeout_kw)
        elif op == "get":
            result = web_gemini_styles.get_style(style_ref, **timeout_kw)
        elif op == "add":
            if style_ref:
                raise ValueError("style add does not take a target style; use --name to set its name")
            result = web_gemini_styles.add_style(
                name=args.name,
                references=args.reference or (),
                assets=args.asset or (),
                guidelines=args.guidelines,
                guidelines_file=args.guidelines_file,
                colours=args.colours or (),
                headline_font=args.headline_font,
                paragraph_font=args.paragraph_font,
                accent_font=args.accent_font,
                **timeout_kw,
            )
        elif op == "edit":
            result = web_gemini_styles.edit_style(
                style_ref,
                name=args.name,
                references=args.reference or (),
                assets=args.asset or (),
                guidelines=args.guidelines,
                guidelines_file=args.guidelines_file,
                colours=args.colours or (),
                headline_font=args.headline_font,
                paragraph_font=args.paragraph_font,
                accent_font=args.accent_font,
                clear_references=args.clear_references,
                clear_assets=args.clear_assets,
                clear_colours=args.clear_colours,
                remove_fonts=args.remove_font or (),
                clear_fonts=args.clear_fonts,
                **timeout_kw,
            )
        else:
            if not args.yes:
                raise ValueError("style delete requires --yes to confirm deletion")
            result = web_gemini_styles.delete_style(style_ref, **timeout_kw)
    except ValueError as exc:
        result = {"ok": False, "target": "gemini", "reason": str(exc)}

    if args.json:
        _print(result, True)
        return 0 if result.get("ok") else 1
    if not result.get("ok"):
        print(result.get("reason") or result.get("error") or f"Gemini style {op} failed", file=sys.stderr)
        return 1
    if op == "list":
        styles = result.get("styles") or []
        if not styles:
            print("No custom styles in Gemini Library")
            return 0
        for item in styles:
            handle = f"  {item['handle']}" if item.get("handle") else ""
            print(f"  {item['index']:3d}. {item['name']}{handle}  ({item['id']})")
        return 0
    if op == "get":
        handle = f" ({result['handle']})" if result.get("handle") else ""
        print(f"{result.get('name') or 'Untitled style'}{handle}  [{result.get('id', '')}]")
        print(f"  url: {result.get('url', '')}")
        print(f"  references: {result.get('referencesCount', 0)}, assets: {result.get('assetsCount', 0)}")
        if result.get("colours"):
            print(f"  colours: {', '.join(result['colours'])}")
        return 0
    if op == "delete":
        deleted = result.get("deleted") or {}
        print(f"Deleted style {deleted.get('name') or ''} ({deleted.get('id') or ''})".strip())
        return 0
    print(f"{result.get('name') or 'Untitled style'}  {result.get('url', '')}".strip())
    return 0


def _web_comic(args):
    from orchestrator import web_gemini_notebook

    target = (args.target or "").strip()
    if args.all or target != "gemini-notebook":
        print("Use aao web comic gemini-notebook", file=sys.stderr)
        return 1
    forbidden = ("reference", "file", "repo", "mode", "expect", "chat", "project", "aspect", "voice",
                 "resolution", "quality", "duration", "count", "characters", "start_frame", "end_frame",
                 "lyrics", "instrumental", "song", "item", "limit", "length")
    if any(getattr(args, name, None) for name in forbidden):
        print("Comic commands accept --notebook or --job, plus --prompt, --style, --comic-length, --format, "
              "--timeout, --out, --wait, --download, --list", file=sys.stderr)
        return 1
    flow_only = FLOW_MEDIA_OPTIONS + ("lyrics", "length", "instrumental", "song")
    if any(getattr(args, name) is not None for name in flow_only):
        print("Flow generation settings do not apply to web comic", file=sys.stderr)
        return 1

    if args.comic_list:
        jobs = web_gemini_notebook.list_jobs()
        if args.json:
            _print({"ok": True, "target": target, "kind": "comic", "jobs": jobs}, True)
            return 0
        if not jobs:
            print("No comic jobs")
            return 0
        for job in jobs:
            files = job.get("files") or []
            extra = f"  → {files[0]}" if files else ""
            print(f"  {job['id']:14} {job.get('status', '?'):12} {job.get('notebook_id', '')}{extra}")
        return 0

    job_id = (args.job or "").strip()
    notebook = (args.notebook or "").strip()
    if job_id and notebook:
        print("Use either --notebook (start) or --job (status/wait/download), not both", file=sys.stderr)
        return 1
    if not job_id and not notebook:
        print("web comic requires --notebook to start or --job to check (see --list)", file=sys.stderr)
        return 1

    timeout = 1200 if args.timeout is None else args.timeout
    if timeout <= 0:
        print("--timeout must be positive", file=sys.stderr)
        return 1

    try:
        if notebook:
            result = web_gemini_notebook.start_comic(
                notebook,
                prompt=args.prompt or "",
                style=args.style,
                length=args.comic_length,
                format=args.format,
            )
            if result.get("ok") and args.wait and result.get("job"):
                out_base = Path(args.out).expanduser().resolve()
                directory = out_base / f"gemini-notebook-comic-{result['job']}"
                directory.mkdir(parents=True, exist_ok=True)
                result = web_gemini_notebook.wait_comic(
                    result["job"], directory, timeout_s=timeout, download=True,
                )
        elif args.download:
            directory = Path(args.out).expanduser().resolve() / f"gemini-notebook-comic-{job_id}"
            directory.mkdir(parents=True, exist_ok=True)
            status = web_gemini_notebook.check_comic(job_id)
            if not status.get("ok"):
                result = status
            elif status.get("status") != "ready" and status.get("status") != "downloaded":
                result = {**status, "ok": False, "reason": f"comic is {status.get('status')}, not ready to download"}
            else:
                result = web_gemini_notebook.download_comic(job_id, directory)
        elif args.wait:
            directory = Path(args.out).expanduser().resolve() / f"gemini-notebook-comic-{job_id}"
            directory.mkdir(parents=True, exist_ok=True)
            result = web_gemini_notebook.wait_comic(job_id, directory, timeout_s=timeout, download=True)
        else:
            result = web_gemini_notebook.check_comic(job_id)
    except (OSError, ValueError) as exc:
        result = {"ok": False, "error": str(exc)}

    files = result.get("files") or ([result["path"]] if result.get("path") else [])
    result = {**result, "target": target, "kind": "comic", "files": files}
    if not _print(result, args.json):
        if result.get("job") and result.get("status") == "generating" and notebook and not args.wait:
            print(f"job {result['job']} (poll: aao web comic gemini-notebook --job {result['job']})")
        for path in files:
            print(path)
        if not result.get("ok"):
            print(result.get("reason") or result.get("error") or "Web comic failed", file=sys.stderr)
            url = result.get("url")
            if url:
                print(url, file=sys.stderr)
    return 0 if result.get("ok") else 1


def cmd_web(args):
    from orchestrator import drivers, web

    if args.action == "comic":
        return _web_comic(args)
    if args.action in ("image", "video", "audio"):
        return _web_media(args)
    if args.action in ("library", "download"):
        return _web_library(args)
    if args.action == "style":
        return _web_style(args)
    if args.reference:
        print("--reference applies to web video, web image flow and web audio muse", file=sys.stderr)
        return 1
    if any(getattr(args, name) is not None for name in FLOW_MEDIA_OPTIONS + FLOW_MUSIC_OPTIONS):
        print("Flow generation settings apply to web image, video or audio", file=sys.stderr)
        return 1
    if args.action == "quota":
        return _web_quota(args)
    if args.action in ("sessions", "read"):
        from orchestrator import web_autoclaw

        if args.target != "autoclaw" or args.all:
            print(f"Use aao web {args.action} autoclaw", file=sys.stderr)
            return 1
        try:
            result = web_autoclaw.control(args.action, chat=args.chat)
        except ValueError as exc:
            result = {"ok": False, "reason": str(exc)}
        if args.json:
            _print(result, True)
        elif not result.get("ok"):
            print(result.get("reason") or result.get("error"), file=sys.stderr)
        elif args.action == "sessions":
            if not result["sessions"]:
                print("No AutoClaw sessions")
            for session in result["sessions"]:
                workspace = f" ({session['workspace']})" if session["workspace"] else ""
                print(f"  {session['status']:12} {session['title']}{workspace}")
        else:
            print(f"{result['session']} [{result['status']}]")
            for message in result["messages"]:
                print(f"\n{message['role']}: {message['text']}")
        return 0 if result.get("ok") else 1
    if args.action == "tabs":
        tabs = web.list_tabs(args.target if args.target and not args.all else None)
        open_now = web.open_sessions()
        payload = {"open_browsers": sorted(open_now), "tabs": tabs}
        if args.json:
            _print(payload, True)
            return 0
        any_row = False
        for login, entries in sorted(tabs.items()):
            browser_open = f"aao-web-{login}" in open_now
            if not entries and not browser_open:
                continue
            any_row = True
            state = "open" if browser_open else "closed"
            print(f"  {login:14} ({state})  {len(entries)} tracked tab(s)")
            for tid, info in sorted(entries.items()):
                label = tid.removeprefix("aao-tab:")
                kind = "ephemeral" if info.get("ephemeral") else "session"
                print(f"    - {label} [{kind}, pid={info.get('pid')}]")
        if not any_row:
            print("  (no open web browsers or tracked agent tabs)")
        return 0
    targets = list(web.TARGETS) if args.all or not args.target else [args.target]
    if any(target not in web.TARGETS for target in targets):
        print(f"Unknown web target: {args.target}", file=sys.stderr)
        return 1
    if args.action == "close":  # browsers stay open between commands (AAO_WEB_KEEP_OPEN); close tab/browser here
        force = bool(getattr(args, "force", False))
        names = {web.login_name(t) for t in targets if web.is_open(t)}
        failed_close = 0
        for name in sorted(names):
            ok, _, err = web.close_target(name, force=force)
            if not ok:
                print(f"  {name}: {err}", file=sys.stderr)
                failed_close += 1
            elif web.current_session() and not force:
                print(f"  closed tab {web.current_session()} in {name}")
            else:
                print(f"  closed {name}")
        return 1 if failed_close else 0
    failed = 0
    for target in targets:
        if args.action == "login":
            result = web.login(target)
        elif args.action == "status":
            result = web.status(target)
        elif target in {"autoclaw", "antigravity"} and (args.target != target or args.all):
            continue  # Remote agent prompts require an explicit target.
        elif target == "autoclaw" and args.prompt is None:
            result = {"ok": False, "reason": "AutoClaw requires an explicit --prompt and --chat"}
        elif target == "antigravity" and args.prompt is None:
            result = {"ok": False, "reason": "Antigravity Web requires an explicit --prompt"}
        else:
            prompt, expect = drivers.check_prompt() if args.prompt is None else (args.prompt, None)
            try:
                result = web.ask(target, prompt, args.expect or expect, chat=args.chat,
                                 files=args.file, repo=args.repo, mode=args.mode,
                                 timeout_s=120 if args.timeout is None else args.timeout)
            except (ValueError, FileNotFoundError) as exc:
                result = {"ok": False, "error": str(exc)}
        good = result.get("ok", result.get("loggedIn"))
        failed += not good
        if args.json and args.target == target and target in {"autoclaw", "antigravity"} and not args.all and args.action != "login":
            _print(result, True)
            continue
        detail = result.get("reason") or result.get("error") or result.get("url") or ""
        print(f"  {target:16} {'OK ' if good else 'NO '} {detail}")
        if result.get("taskStatus"):
            print(f"  {'':16} task: {result['taskStatus']}")
        if target == "gemini":
            _print_gemini_question(result.get("question"))
        if result.get("thinking"):
            print(result["thinking"], file=sys.stderr)
        if result.get("reply"):
            reply = result["reply"] if target in {"grok", "autoclaw", "antigravity"} else result["reply"][:500]
            print(f"  {'':16} reply: {reply}")
    return 1 if failed else 0


# Claude calls groups "sections" (chats and Code tab alike), ChatGPT calls them "projects"; every
# name works on the command line.
SECTION_ALIASES = {"sections": "groups", "new-section": "new-group", "delete-section": "delete-group",
                   "unsection": "ungroup"}
PROJECT_ALIASES = {"projects": "groups", "new-project": "new-group", "delete-project": "delete-group",
                   "unproject": "ungroup"}
NOTEBOOK_ALIASES = {"notebooks": "groups", "new-notebook": "new-group", "delete-notebook": "delete-group",
                    "unnotebook": "ungroup"}  # Gemini


def cmd_chats(args):
    from orchestrator import web_chats

    op = SECTION_ALIASES.get(args.op) or PROJECT_ALIASES.get(args.op) or NOTEBOOK_ALIASES.get(args.op) or args.op
    word = web_chats.RECIPES.get(args.target, {}).get("groupWord", "section")
    if op == "delete-group" and not args.yes:
        what = {"chatgpt": "(refused while it has chats: ChatGPT deletes a project's chats with it)",
                "grok": "(its chats stay as standalone chats)",
                "gemini": "(refused while it has sources or chats: Gemini deletes them in Gemini and NotebookLM)",
                }.get(args.target, "(its chats go back to Recents)")
        print(f"  deleting {word} {args.name!r} needs --yes {what}")
        return 1
    kwargs = {
        "list": {"group": getattr(args, "group", None), "status": getattr(args, "status", None)}, "groups": {},
        "read": {"chat": getattr(args, "chat", None), "group": getattr(args, "group", None)},
        "search": {"query": getattr(args, "query", None), "kind": getattr(args, "kind", None)},
        "pin": {"chat": getattr(args, "chat", None)}, "unpin": {"chat": getattr(args, "chat", None)},
        "move": {"chat": getattr(args, "chat", None), "group": getattr(args, "group", None),
                 "create": getattr(args, "create", False)},
        "ungroup": {"chat": getattr(args, "chat", None)},
        "new-group": {"group": getattr(args, "name", None), "chat": getattr(args, "chat", None)},
        "delete-group": {"group": getattr(args, "name", None)},
        "auto": {},
        "download": {"chat": getattr(args, "chat", None)},
        "attention": {"chat": getattr(args, "chat", None)},
        "answer": {"chat": getattr(args, "chat", None), "choice": getattr(args, "choice", None),
                   "text": getattr(args, "text", None)},
    }[op]
    if op == "new-group" and kwargs["chat"]:  # create the group by moving the chat into it
        op, kwargs = "move", {"chat": kwargs["chat"], "group": kwargs["group"], "create": True}
    if op == "groups":
        kwargs["allGroups"] = True  # every group, not only the ones the sidebar shows
    if op in ("attention", "answer", "auto", "download") and args.target != "gemini":
        print(f"  chats {op} is only for gemini" + (" (Codex: aao codex attention|answer)" if args.target == "chatgpt" else ""),
              file=sys.stderr)
        return 1
    if op == "auto":
        # progress goes to stderr under --json, so stdout stays one document
        report = lambda line: print(line, file=sys.stderr if args.json else sys.stdout, flush=True)
        result = web_chats.auto_answer(args.chat, args.times, wait_s=args.wait, report=report)
        if args.json:
            print(json.dumps(result, indent=1))
        else:
            print(f"  stopped after {len(result['clicked'])}/{args.times}: {result.get('reason') or result.get('error')}"
                  + (f"  {result['url']}" if result.get("url") else ""))
            _print_gemini_question(result.get("question"))
        return 0 if result["ok"] else 1
    if op == "download":
        if args.item or args.all:
            result = web_chats.download_files(args.chat, args.out, items=args.item or (), download_all=args.all)
        else:
            result = web_chats.session("gemini", "files", **kwargs)
        if args.json:
            print(json.dumps(result, indent=1))
        else:
            _print_gemini_files(result)
        return 0 if result.get("ok") else 1
    result = web_chats.session(args.target, "list" if op == "groups" else op, **kwargs)
    if args.json:
        print(json.dumps(result, indent=1))
    elif op in ("list", "groups") and result.get("sections") is not None:
        for s in result["sections"]:
            if op == "groups" and s["kind"] != "group":
                continue
            if args.group and s["name"] != args.group:
                continue
            flag = "".join(f" ({x})" for x, on in (("pinned", s.get("pinned")), ("collapsed", s["collapsed"]),
                                                    ("more not shown", s.get("more"))) if on)
            kind = word if s["kind"] == "group" else s["kind"]
            print(f"  [{kind}] {s['name']}  {len(s['items'])} item(s){flag}")
            if op == "list":
                for c in s["items"]:
                    extra = " · ".join(x for x in (c.get("status"), c.get("detail")) if x)
                    print(f"      {c['title'][:60]:60} {c.get('url') or ''}  {extra[:90]}".rstrip())
    elif op == "read" and result.get("ok"):
        state = result.get("taskStatus") or result.get("status") or ("working" if result.get("working") else "idle")
        print(f"  {result.get('title') or ''}  [{state}]  {result.get('url')}")
        print(f"    last prompt: {(result.get('lastPrompt') or '')[:300]}")
        print(f"    reply: {(result.get('reply') or '')[:1500]}")
        if result.get("actions"):
            print(f"    buttons: {', '.join(result['actions'])}")
        _print_gemini_question(result.get("question"))
    elif op == "attention" and result.get("ok"):
        for c in result["chats"]:
            print(f"  {c.get('title') or ''}  [{c.get('taskStatus') or c.get('status') or 'idle'}]  {c['url']}")
            _print_gemini_question(c.get("question"))
            if not c.get("question"):
                print("    waiting for you, but no question could be read: open the chat")
        if result.get("working"):
            print("  still working; no question yet")
        elif not result["chats"]:
            print(f"  nothing waiting ({result['checked']} chat(s) checked)")
            if not args.chat:
                print("  only Task badges are scanned; name a chat to find a question in it")
        if result.get("skipped"):
            print(f"  {result['skipped']} more waiting chat(s) not opened")
    elif op == "answer":
        if result.get("ok"):
            print(f"  sent: {result['sent'][:200]}  {result['url']}")
        else:
            print(f"  NO {result.get('reason') or result.get('error')}")
            if result.get("choices"):
                print(f"      choices: {', '.join(result['choices'])}")
    elif op == "search" and result.get("results") is not None:
        for c in result["results"]:
            print(f"  {c['type'] or '':13} {c['title'][:60]:60} {c['url'] or c['id']}")
        if not result["results"]:
            print("  no results")
    else:
        chat = result.get("chat") or {}
        arrow = "from" if op == "ungroup" else "->"
        what = " ".join(x for x in (chat.get("title") or chat.get("id"), result.get("group") and f"{arrow} {result['group']}") if x)
        state = "OK " if result.get("ok") else "NO "
        note = result.get("reason") or result.get("error") or ("done" if result.get("changed") else "")
        print(f"  {args.op:12} {state} {what}  {note}")
        if result.get("items"):
            print(f"      {result.get('menu')} menu: {', '.join(result['items'])}")
        for m in result.get("matches") or []:
            print(f"      {m['id']}  {m['title']}")
    return 0 if result.get("ok") else 1


def _print_gemini_files(result):
    if not result.get("ok"):
        print(f"  NO {result.get('reason') or result.get('error')}")
    for f in result.get("saved") or []:
        print(f"  saved: {f['path']}")
    if "saved" in result:
        return
    for f in result.get("files") or []:
        print(f"  {f['n']:3}. {f['name']}  (reply {f['reply']})")
    for link in result.get("links") or []:
        print(f"  link: {link['text']}  {link['url']}")
    if result.get("ok") and not result.get("files"):
        print("  no files in this chat")


def _print_gemini_question(q, indent="    "):
    if not q:
        return
    print(f"{indent}question{'' if q.get('blocking') else ' (optional)'}: {q.get('text') or ''}")
    for number, choice in enumerate(q.get("choices") or [], 1):
        print(f"{indent}  {number}. {choice}")
    if q.get("freeText"):
        print(f"{indent}  or your own answer (--text)")
    if q.get("buttons"):
        print(f"{indent}  buttons: {', '.join(q['buttons'])}")


def _print_question(q, indent="    "):
    """One step of a Codex question (request input): what it asks and what can be pressed."""
    print(f"{indent}step {q['step']}/{q['steps']}: {q.get('question') or q['title']}" + ("  [HUMAN: secrets needed]" if q.get("humanOnly") else ""))
    if q.get("description"):
        print(f"{indent}  {q['description'][:300]}")
    for i in q.get("items") or []:
        print(f"{indent}  {i['label']}: {i['value'][:120]}")
    for f in q.get("fields") or []:
        state = "filled" if f["filled"] else "EMPTY"
        print(f"{indent}  {f['kind']} {f['name']}: {state}" + (f"  ({f['scope']})" if f.get("scope") else ""))
    for o in q.get("options") or []:
        print(f"{indent}  option{' [x]' if o['selected'] else ''}: {o['label']}")
    if q.get("freeText"):
        print(f"{indent}  free text: {q['freeText']['label']}")
    acts = ", ".join(a["label"] + ("" if a["enabled"] else " (disabled)") for a in q.get("actions") or [])
    print(f"{indent}  actions: {acts}, Dismiss")


def cmd_codex(args):
    from orchestrator import web_codex

    kw = {"timeout_s": args.timeout}
    if args.op in ("read", "attention", "answer", "send", "wait", "archive"):
        kw["thread"] = getattr(args, "thread", None)
    if args.op == "answer":
        kw.update(choice=args.choice, text=args.text, noSend=args.no_send, step=args.step)
    if args.op in ("new", "send"):
        kw.update(prompt=args.prompt, wait=args.wait)
    if args.op == "new":
        kw.update(env=args.env, workIn=args.work_in, computer=args.computer, permission=args.permission,
                  model=args.model, effort=args.effort)
    result = web_codex.session(args.op, **kw)
    if args.op == "threads" and result.get("ok"):
        # keep the dashboard's Codex cloud list current (codex cloud list misses these threads)
        from orchestrator import machines

        machines.refresh_codex_cloud(result)
    if args.json:
        print(json.dumps(result, indent=1))
        return 0 if result.get("ok") else 1
    if not result.get("ok"):
        print(f"  NO {result.get('reason') or result.get('error')}")
        for m in result.get("matches") or []:
            print(f"      {m['id']}  {m['title']}")
        if result.get("choices"):
            print(f"      choices: {', '.join(result['choices'])}")
        if result.get("question"):
            _print_question(result["question"])
    for t in result.get("threads") or []:
        if args.op == "threads":
            print(f"  {t['title'][:48]:48} {t['runsOn'] or '?':8} {t['url']}")
            continue
        print(f"  {t['title']}  {t['url']}" + (f"  environment needs attention: {t['environmentAttention']}" if t.get("environmentAttention") else ""))
        for q in (t.get("attention") or {}).get("steps") or []:
            _print_question(q)
    if args.op == "attention" and result.get("ok") and not result.get("threads"):
        print(f"  nothing waiting ({result.get('checked')} thread(s) checked)")
    if args.op == "archive" and result.get("ok"):
        print(f"  archived {result.get('title') or result['id']}")
    if args.op in ("read", "new", "send", "wait") and result.get("id"):
        state = result.get("status") or ("working" if result.get("working") else "idle")
        print(f"  {result.get('title') or ''}  [{state}]  {result.get('url')}")
        if result.get("settings"):
            print("    " + "  ".join(f"{k}: {v}" for k, v in result["settings"].items() if v))
        e = result.get("edits")
        work = " ".join(x for x in (result.get("worked"), e and f"{e['summary']} +{e.get('added') or 0} -{e.get('removed') or 0}") if x)
        if work:
            print(f"    last turn: {work}")
        for f in (e or {}).get("files") or []:
            print(f"      {f['path']}  +{f['added']} -{f['removed']}")
        if e and e.get("notListed"):
            print(f"      ... {e['notListed']} more file(s) not listed")
        for pr in result.get("pullRequests") or []:
            print(f"    PR {pr}")
        for line in result.get("actions") or []:
            print(f"    · {line[:160]}")
        if result.get("turns") == 0:
            print("    (the page shows no messages for this thread)")
        if result.get("environmentAttention"):
            print(f"    environment needs attention: {result['environmentAttention']}")
        print(f"    last prompt: {(result.get('lastPrompt') or '')[:200]}")
        print(f"    reply: {(result.get('reply') or '')[:1500]}")
        for q in (result.get("attention") or {}).get("steps") or []:
            _print_question(q)
    if args.op == "answer" and result.get("ok"):
        what = f"answered {result['answered']!r}" if result.get("answered") else f"pressed {result.get('pressed')}"
        print(f"  {what} on step {result.get('step')} ({result.get('title')})")
        if result.get("next"):
            _print_question(result["next"])
        else:
            print("    no question open any more")
    return 0 if result.get("ok") else 1


def _print_session(r):
    from orchestrator import web_code

    state = "working" if r.get("working") else "idle"
    status = f" · {r['rowStatus']}" if r.get("rowStatus") else ""
    print(f"  {r.get('title') or ''}  [{state}{status}]  {r.get('url') or ''}")
    print(f"    runs on {web_code.where_label(r)}")
    if r.get("usage"):
        print(f"    usage {r['usage']}")
    if r.get("usageLimit"):
        print(f"    banner (may be left from an earlier turn): {r['usageLimit']}")
    where = " · ".join(x for x in (r.get("environment"), r.get("connection")) if x)
    if where or r.get("repos") or r.get("branch"):
        print(f"    environment {where or '-'}  repo {', '.join(r.get('repos') or []) or '-'}  branch {r.get('branch') or '-'}")
    for pr in r.get("pullRequests") or []:
        print(f"    PR {pr['url']} {pr.get('state') or ''}")
    if r.get("lastPrompt"):
        print(f"    last prompt: {r['lastPrompt'][:200]}")
    if r.get("reply"):
        print(f"    reply: {r['reply'][:1500]}")


def cmd_code(args):
    from orchestrator import web_chats, web_code

    if args.op == "sessions":
        result = web_code.sessions()
        if args.json:
            print(json.dumps(result, indent=1))
        for s in result.get("sections") or []:
            if not args.json:
                print(f"  [{'section' if s['kind'] == 'group' else s['kind']}] {s['name']}")
                for c in s["items"]:
                    extra = " · ".join(x for x in (c.get("status"), c.get("pr") and f"PR {c['pr']}") if x)
                    print(f"      {c['title'][:42]:42} {web_code.where_label(c)[:30]:30} {c['id']:32} {extra}")
        if not result.get("ok") and not args.json:
            print(f"  NO {result.get('reason') or result.get('error')}")
        return 0 if result.get("ok") else 1
    if args.op in ("projects", "project", "project-send"):
        op = {"project": "project-read"}.get(args.op, args.op)
        kw = {"timeout_s": args.timeout}
        if args.op != "projects":
            kw.update(project=args.project, last=args.last if args.op == "project" else 6)
        if args.op == "project-send":
            kw.update(prompt=args.prompt, wait=args.wait)
        result = web_code.session(op, **kw)
        if args.json:
            print(json.dumps(result, indent=1))
            return 0 if result.get("ok") else 1
        if not result.get("ok"):
            print(f"  NO {result.get('reason') or result.get('error')}")
        for p in result.get("projects") or []:
            print(f"  {p['name'][:40]:40} {p['detail'][:30]:30} {p['url']}")
        if result.get("name"):
            print(f"  project {result['name']}  (coordinator {result.get('model') or '?'})  {result['url']}")
            if result.get("usage"):
                print(f"    usage {result['usage']}")
            if result.get("usageLimit"):
                print(f"    banner (may be left from an earlier turn): {result['usageLimit']}")
            print("    " + "  ".join(f"{g['name']}: {g['count']}" for g in result.get("groups") or []))
            for t in result.get("threads") or []:
                print(f"    thread [{t['status']}] {t['title']}")
            for m in result.get("messages") or []:
                print(f"    {m['from']}: {m['text'][:600]}")
        return 0 if result.get("ok") else 1
    kw = {"timeout_s": args.timeout}
    if args.op in ("send", "new"):
        kw.update(prompt=args.prompt, wait=args.wait)
    if args.op == "new":
        kw.update(repo=args.repo, env=args.env, permission=args.permission)
    result = web_code.session(args.op, getattr(args, "session", None), **kw)
    if args.json:
        print(json.dumps(result, indent=1))
    else:
        if not result.get("ok"):
            print(f"  NO {result.get('reason') or result.get('error')}")
            for c in result.get("choices") or []:
                print(f"      {c}")
            for m in result.get("matches") or []:
                print(f"      {m['id']}  {m['title']}")
        if result.get("url") or result.get("title"):
            _print_session(result)
    return 0 if result.get("ok") else 1


def cmd_grok(args):
    from orchestrator import web, web_grok

    try:
        if args.op == "chat":
            result = web_grok.chat(args.prompt, chat_ref=args.chat, expect=args.expect, timeout_s=args.timeout)
        elif args.op == "image":
            result = web_grok.generate_image(args.prompt, quality=args.quality, aspect_ratio=args.aspect,
                                             count=args.count, references=args.upload or (),
                                             mentions=args.ref or (), picks=args.pick or (), dry_run=args.dry_run,
                                             download_dir=args.out, timeout_s=args.timeout)
        elif args.op == "video":
            result = web_grok.generate_video(args.prompt, resolution=args.res, duration=args.duration,
                                             aspect_ratio=args.aspect, image=args.image, last_frame=args.last_frame,
                                             middle_frame=args.middle_frame, loop=args.loop, audio=args.audio,
                                             voice=args.voice, mentions=args.ref or (), picks=args.pick or (),
                                             dry_run=args.dry_run, download_dir=args.out, timeout_s=args.timeout)
        elif args.op == "library":
            result = web_grok.list_library(args.source)
        elif args.op == "template":
            if args.action == "list":
                result = web_grok.list_templates()
            elif args.action == "show":
                result = web_grok.template_info(args.template)
            else:
                result = web_grok.run_template(args.template, images=args.image or (), choices=args.choose or (),
                                               texts=args.text or (), dry_run=args.dry_run,
                                               download_dir=args.out, timeout_s=args.timeout)
        elif args.op == "reference":
            if args.action == "list":
                result = web_grok.list_references(args.category)
            elif args.action == "new":
                result = web_grok.create_reference(args.title, images=args.image, voices=args.voice or (),
                                                   description=args.description, category=args.category)
            elif args.action == "edit":
                result = web_grok.edit_reference(args.name, title=args.title, description=args.description,
                                                 images=args.image or (), voices=args.voice or (),
                                                 replace_media=args.replace_media)
            elif not args.yes:
                result = {"ok": False, "error": f"deleting @{args.name.lstrip('@')} needs --yes"}
            else:
                result = web_grok.delete_reference(args.name)
        elif args.op == "draw":
            result = web_grok.draw(args.prompt, sketch=args.sketch, strokes=args.strokes, style=args.style,
                                   aspect_ratio=args.aspect, brush=args.brush, download_dir=args.out,
                                   timeout_s=args.timeout)
        elif args.op == "canvas" and args.list:
            result = web_grok.list_canvases()
        elif args.op == "canvas":
            result = web_grok.canvas(args.prompt, canvas_ref=args.canvas, files=args.file or (),
                                     notes=args.note or (), board_images=args.board_image or (),
                                     download_dir=args.out, timeout_s=args.timeout)
        elif args.op == "attach":
            result = web_grok.attach(args.config)
        elif args.op == "install-browser":
            ok, out, error = web._run(["playwright-cli", "install-browser", "chromium"], timeout=600)
            result = {"ok": ok, "output": out, "error": error}
        else:
            from orchestrator import web_grok_api

            if args.op == "mcp":
                web_grok_api.mcp()
            else:
                web_grok_api.serve(args.port)
            return 0
    except ModuleNotFoundError as exc:
        if exc.name not in {"mcp", "fastapi", "pydantic", "uvicorn"}:
            raise
        result = {"ok": False, "error": "install the Grok server dependencies with uv sync --extra grok-api"}
    except (OSError, ValueError) as exc:
        result = {"ok": False, "error": str(exc)}

    if not _print(result, args.json):
        if result.get("thinking"):
            print(result["thinking"], file=sys.stderr)
        if result.get("response"):
            print(result["response"])
        for ref in result.get("references", []) if args.op == "reference" else []:
            print(f"@{ref['name']}" + ("  (sample)" if ref.get("sample") else ""))
        if result.get("ok") and result.get("reference"):
            print(f"Created @{result['reference']}")
        if result.get("ok") and result.get("deleted"):
            print(f"Deleted @{result['deleted']}")
        if result.get("ok") and result.get("updated"):
            print(f"Updated @{result['updated']}")
        for item in result.get("items", []):
            extra = item.get("duration") or item.get("type") or ""
            print(f"{item['index']:>3}  {item['name']}" + (f"  ({extra})" if extra else ""))
        for item in result.get("templates", []):
            print(f"{item['slug'].removeprefix('imagine-'):<26} {item['name']}")
        for item in result.get("canvases", []):
            print(f"{item['project'][:40]:<40}  {item['canvas_url']}")
        template = result.get("template") if isinstance(result.get("template"), dict) else None
        if template and (args.op == "template" and args.action == "show" or not result.get("ok")):
            print(f"{template['name']}: {template['description']}")
            for section in template["sections"]:
                detail = ", ".join(section["options"]) or section.get("limit") or ""
                print(f"  {section['label']} [{section['kind']}{', optional' if section['optional'] else ''}]"
                      + (f": {detail}" if detail else ""))
        if result.get("dry_run"):
            state = {key: result[key] for key in ("prompt_text", "attachments", "settings", "ready", "images",
                                                  "selected") if key in result}
            print("Dry run (not submitted): " + json.dumps(state))
        for path in result.get("files", []):
            print(path)
        if result.get("canvas_url"):
            print(result["canvas_url"])
        if result.get("output"):
            print(result["output"].rstrip())
        if not result.get("ok"):
            print(result.get("reason") or result.get("error") or "Grok operation failed", file=sys.stderr)
            for error in result.get("errors", []):
                print(error, file=sys.stderr)
        elif args.op == "attach":
            print("Attached the Grok session to the configured CDP browser")
    return 0 if result.get("ok") else 1


def _grok_parser(sub):
    from typing import get_args

    from orchestrator import web_grok

    p = sub.add_parser("grok", help="Grok chat, Imagine generation, and local integrations")
    p.add_argument("--json", action="store_true", help="return structured results for one operation")
    p.add_argument("--session", help="isolate this agent in its own tab inside the shared Chrome browser (or set AAO_WEB_SESSION)")
    p.set_defaults(func=cmd_grok)
    ops = p.add_subparsers(dest="op", required=True)
    chat = ops.add_parser("chat", help="send a text prompt and print the full reply")
    chat.add_argument("prompt")
    chat.add_argument("--chat", help="continue an existing chat by ID, URL, or title")
    chat.add_argument("--expect", help="require a regex match in the reply")
    chat.add_argument("--timeout", type=float, default=120)
    image = ops.add_parser("image", help="generate and download Grok Imagine images")
    image.add_argument("--quality", choices=get_args(web_grok.Quality))
    image.add_argument("--count", choices=get_args(web_grok.Count))
    image.add_argument("--upload", action="append", help="local image to upload with the prompt (repeatable)")
    video = ops.add_parser("video", help="generate and download a Grok Imagine video")
    video.add_argument("--res", choices=get_args(web_grok.Resolution), default="480p")
    video.add_argument("--duration", choices=get_args(web_grok.Duration), default="6s")
    video.add_argument("--image", help="local first frame (the image to animate)")
    video.add_argument("--middle-frame", help="local intermediate frame (needs --image)")
    video.add_argument("--last-frame", help="local last frame (needs --image)")
    video.add_argument("--loop", action="store_true", help="loop: start and end on --image")
    video.add_argument("--audio", action=argparse.BooleanOptionalAction, default=None,
                       help="turn the Video audio switch on or off (default: leave it)")
    video.add_argument("--voice", help="preset voice from the Audio tab (see grok library voices)")
    for media in (image, video):
        media.add_argument("--aspect", choices=get_args(web_grok.Aspect))
        media.add_argument("--ref", action="append", metavar="NAME",
                           help="saved Imagine reference to mention as @NAME (repeatable; see grok reference list)")
        media.add_argument("--pick", action="append", metavar="SOURCE:WHICH",
                           help="attach from the library: generation:N (1 = newest) or upload:NAME|N (repeatable)")
        media.add_argument("--dry-run", action="store_true", help="set everything up but do not submit")
    library = ops.add_parser("library", help="list the Imagine toolbox library: generations, uploads, or voices")
    library.add_argument("source", choices=get_args(web_grok.Library))
    template = ops.add_parser("template", help="list, describe, or run Imagine templates")
    template_ops = template.add_subparsers(dest="action", required=True)
    template_ops.add_parser("list", help="list templates")
    show = template_ops.add_parser("show", help="describe a template's sections and options")
    show.add_argument("template", help="slug or name, e.g. photo-edit")
    run = template_ops.add_parser("run", help="fill a template and download its results")
    run.add_argument("template", help="slug or name, e.g. photo-edit")
    run.add_argument("--image", action="append", metavar="[SECTION=]FILE", help="image for a section (repeatable)")
    run.add_argument("--choose", action="append", metavar="SECTION=OPTION", help="pick an option (repeatable)")
    run.add_argument("--text", action="append", metavar="SECTION=TEXT", help="fill a text box (repeatable)")
    run.add_argument("--dry-run", action="store_true", help="fill the form but do not submit")
    draw = ops.add_parser("draw", help="sketch on the Imagine Draw canvas and generate from it")
    draw.add_argument("--sketch", help="local image replayed as brush strokes (colors snap to the Draw palette)")
    draw.add_argument("--strokes", help='JSON file: [{"points": [[x, y], ...], "color": "#rrggbb", "size": n}], 0..1 coords')
    draw.add_argument("--style", choices=get_args(web_grok.DrawStyle))
    draw.add_argument("--aspect", choices=get_args(web_grok.DrawAspect))
    draw.add_argument("--brush", type=int, help="brush size; a sketch is traced one row per brush width")
    canvas = ops.add_parser("canvas", help="create (New canvas) or continue an Imagine Agent canvas")
    canvas.add_argument("prompt", nargs="?", help="message for the canvas agent; omit to only create the canvas")
    canvas.add_argument("--canvas", help="existing canvas URL or agent ID (default: create a new canvas)")
    canvas.add_argument("--file", action="append", help="attach a local file (repeatable)")
    canvas.add_argument("--note", action="append", help="add a text note to the board (repeatable)")
    canvas.add_argument("--board-image", action="append", help="upload a local image onto the board (repeatable)")
    canvas.add_argument("--list", action="store_true", help="list canvases and their URLs")
    for media, timeout in ((image, 300), (video, 600), (draw, 300), (canvas, 600), (run, 600)):
        if media not in (canvas, run):
            media.add_argument("prompt")
        media.add_argument("-o", "--out", default=web_grok.DEFAULT_OUT, help="download directory (default: downloads)")
        media.add_argument("--timeout", type=float, default=timeout, help="seconds to wait for generation")
    reference = ops.add_parser("reference", help="list, create, edit, or delete saved Imagine references (@Name)")
    actions = reference.add_subparsers(dest="action", required=True)
    listing = actions.add_parser("list", help="list references")
    listing.add_argument("--category", choices=get_args(web_grok.Category))
    new = actions.add_parser("new", help="create a reference from images and optional voice clips")
    new.add_argument("title")
    new.add_argument("--image", action="append", required=True, help="reference image (repeatable)")
    new.add_argument("--voice", action="append", help="voice clip (repeatable)")
    new.add_argument("--description")
    new.add_argument("--category", choices=get_args(web_grok.Category), default="Character")
    edit = actions.add_parser("edit", help="rename a reference, change its description, or add or replace its media")
    edit.add_argument("name", help="reference name, with or without @")
    edit.add_argument("--title")
    edit.add_argument("--description")
    edit.add_argument("--image", action="append", help="add an image (repeatable)")
    edit.add_argument("--voice", action="append", help="add a voice clip (repeatable)")
    edit.add_argument("--replace-media", action="store_true", help="remove the current images and clips first")
    delete = actions.add_parser("delete", help="delete a reference")
    delete.add_argument("name", help="reference name, with or without @")
    delete.add_argument("--yes", action="store_true", help="confirm the deletion")
    attach = ops.add_parser("attach", help="use an existing browser or Browserless endpoint over CDP")
    attach.add_argument("--config", required=True, help="Playwright config file containing browser.cdpEndpoint")
    ops.add_parser("install-browser", help="install Playwright Chromium for optional local use")
    serve = ops.add_parser("serve", help="serve Grok operations over loopback HTTP (grok-api extra)")
    serve.add_argument("--port", type=int, default=8000)
    ops.add_parser("mcp", help="serve Grok operations over stdio MCP (grok-api extra)")


def cmd_flow(args):
    from orchestrator import web_flow

    kw = {"timeout_s": args.timeout}
    if args.op == "download":
        result = web_flow.download(args.project, args.media, to=args.to, quality=args.quality, **kw)
    elif args.op == "upload":
        result = web_flow.upload(args.project, args.files, timeout_s=args.timeout)
    elif args.op in ("new-character", "edit-character"):
        fields = dict(name=args.name, body_prompt=args.body_prompt, body_image=args.body_image, info=args.info,
                      voice=args.voice, voice_description=args.voice_description, voice_name=args.voice_name, **kw)
        if args.op == "new-character":
            result = web_flow.create_character(args.project, prompt=args.face_prompt, image=args.face_image, **fields)
        else:
            result = web_flow.edit_character(args.project, args.character, face_prompt=args.face_prompt,
                                             face_image=args.face_image, **fields)
    elif args.op == "read-character":
        result = web_flow.read_character(args.project, args.character, **kw)
    elif args.op == "add-to-scene":
        result = web_flow.session(args.op, project=args.project, media=args.media, scene=args.scene, **kw)
    elif args.op == "save-frame":
        if args.clip < 1 or not 0 <= args.at < 100:
            print("--clip must be positive and --at must be between 0 and 100 percent", file=sys.stderr)
            return 1
        result = web_flow.session(args.op, project=args.project, media=args.media, clip=args.clip, at=args.at, **kw)
    elif args.op == "extend":
        if not args.prompt.strip():
            print("--prompt must describe what happens next", file=sys.stderr)
            return 1
        result = web_flow.session(args.op, project=args.project, media=args.media, prompt=args.prompt, **kw)
    elif args.op == "delete":
        if not args.yes:
            print("  NO deleting a project is permanent (its clips, ingredients and prompts); add --yes")
            return 1
        result = web_flow.session("delete", project=args.project, **kw)
    else:
        if args.op in ("read", "options", "characters"):
            kw["project"] = args.project
        if args.op == "read":
            kw["mediaType"] = args.type
        if args.op == "new":
            kw["title"] = args.title
        result = web_flow.session(args.op, **kw)
    if args.json:
        print(json.dumps(result, indent=1))
        return 0 if result.get("ok") else 1
    if not result.get("ok"):
        print(f"  NO {result.get('reason') or result.get('error')}")
        for c in result.get("choices") or []:
            print(f"      {c}")
        if args.op in ("new-character", "edit-character", "read-character", "extend", "save-frame") and result.get("url"):
            print(f"      Flow page: {result['url']}")
    elif args.op == "add-to-scene":
        print(f"  added video to {result['scene']}")
    elif args.op in ("extend", "save-frame"):
        print(f"  {result['url']}")
    for p in result.get("projects") or []:
        print(f"  {p['title'][:40]:40} {p['id']}")
    if result.get("title") is not None and result.get("url"):
        print(f"  project {result['title']}  {result['url']}  ({len(result.get('media') or [])} media)")
        for m in result.get("media") or []:
            print(f"    {m['index']:>3}  {m['type'] or '?':6} {m['name'][:60]}")
    if result.get("path"):
        print(f"  saved {result['path']}  ({result['quality']})")
    if result.get("uploaded"):
        print(f"  uploaded {result['uploaded']} file(s); newest media are listed first")
    if result.get("character"):
        character = result["character"]
        print(f"  character {character['name']}  {character['url']}")
        for key, label in (("info", "Info"), ("voice", "Voice"), ("voice_description", "Voice performance"),
                           ("face_url", "Face"), ("body_url", "Body")):
            if character.get(key):
                print(f"    {label}: {character[key]}")
    for character in result.get("characters") or []:
        print(f"  {character['name']}")
    if result.get("deleted"):
        print(f"  deleted project {result['deleted']}")
    if args.op == "options" and result.get("ok"):
        for mode, options in result["modes"].items():
            print(f"  {mode.capitalize()}")
            for group in options["toggles"]:
                print("    " + "  ".join(f"[{t['label']}]" if t["selected"] else t["label"] for t in group))
            for model in options["dropdowns"]:
                print(f"    model {model['current']} <- {' | '.join(model['choices'])}")
    return 0 if result.get("ok") else 1


def cmd_accounts(args):
    from orchestrator import accounts, config

    problems = config.validate()
    for a in config.accounts():
        print(f"  {a.id:20} {a.agent:10} {a.tier:5} {a.plan:12} prio {a.priority:<4} hosts {','.join(a.hosts)}"
              f"{'  home ' + a.home if a.home else ''}")
    if args.agent:
        chosen, reasons = accounts.choose(args.agent, args.host)
        print(f"\nnext {args.agent} account on {args.host}: {chosen.id if chosen else '(default login)'}")
        for r in reasons:
            print("  - " + r)
    for p in problems:
        print("  ! " + p)
    return 1 if problems else 0


def cmd_config(args):
    from orchestrator import config

    path = config.CONFIG_PATH
    if args.op == "path":
        print(f"{path}{'' if path.is_file() else '  (missing: run uv run aao config init)'}")
        return 0
    if args.op == "validate":
        if not path.is_file():
            print(f"{path} does not exist; run uv run aao config init (walkthrough: spec/config.md)")
            return 1
        problems = config.validate()
        print("\n".join("  ! " + p for p in problems) or f"{path} OK")
        return 1 if problems else 0
    if path.is_file() and not args.force:
        print(f"{path} already exists; pass --force to overwrite it")
        return 1
    if args.op == "init":
        cfg = config.starter()
        print(f"wrote {config.write_config(cfg)}: this computer ({cfg['local']['label']}), "
              f"{len(cfg['local']['clis'])} CLIs, {len(cfg['hosts'])} herdr machines, no accounts yet")
    else:
        env_path = Path(args.env) if Path(args.env).is_absolute() else ROOT / args.env
        values = config.read_dotenv(env_path)
        if not values:
            print(f"{env_path}: nothing to convert")
            return 1
        cfg, skipped = config.from_flat(values)
        print(f"wrote {config.write_config(cfg)} from {env_path}: "
              f"{len(cfg['hosts'])} hosts, {len(cfg['accounts'])} accounts")
        for key in skipped:
            print(f"  not converted: {key} (not an aao setting; secrets and Docker variables stay in the environment)")
    print("next: uv run aao config validate   (walkthrough: spec/config.md)")
    return 0


def cmd_free_tokens(args):
    errors = free_tokens.validate(read_json(DATA_DIR / "free_tokens.json", {}))
    print("\n".join(errors) or "free_tokens.json OK")
    return 1 if errors else 0


def cmd_projects(args):
    from orchestrator import projects

    if args.op == "validate":
        errors = projects.validate_all()
        print("\n".join(errors) or "projects/*.json OK")
        return 1 if errors else 0
    if args.op == "list":
        for doc in projects.load_all():
            gp = doc["github_project"]
            repos = projects.controlled_repos(doc)
            print(f"  {doc['id']:28} {gp.get('url') or '(no GitHub Project yet)':45} {len(repos)} repo(s): {', '.join(repos)}")
        return 0
    doc = projects.load(args.project)
    if args.op == "sync":
        warnings = projects.sync(doc)
        repos = projects.controlled_repos(doc)
        for path, node in projects.iter_repos(doc["repo"]):
            ext = len(node.get("external") or [])
            print(f"  {path or '.':40} {node.get('name') or node.get('url')}{f'  ({ext} external)' if ext else ''}")
        for w in warnings:
            print("  ! " + w)
        if args.dry_run:
            print(f"  {len(repos)} owned repo(s); not written (--dry-run)")
        else:
            projects.save(doc)
            print(f"  {len(repos)} owned repo(s); wrote {projects.config_path(doc['id']).relative_to(projects.ROOT)}")
        return 0
    if args.op == "setup":
        projects.setup(doc, dry_run=args.dry_run)
        if not args.dry_run:
            projects.save(doc)
        return 0
    if args.op == "status":
        counts = projects.project_status(doc)
        if counts is None:
            print(f"  {doc['id']} has no GitHub Project yet: aao projects setup {doc['id']}")
            return 1
        for name, n in sorted(counts.items(), key=lambda kv: -kv[1]):
            print(f"  {name:16} {n}")
        return 0
    return 1


def cmd_media_serve(_args):
    try:
        from orchestrator.media import serve
    except ModuleNotFoundError as exc:
        print(f"AAO media needs the optional HTTP dependencies: uv sync --extra grok-api ({exc})", file=sys.stderr)
        return 1
    return serve()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="aao", description="any-agent-orchestrator tools")
    parser.add_argument("--session", help="isolate this agent in its own tab inside the shared Chrome browser (or set AAO_WEB_SESSION)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("collect", help="run collectors and write state/*.json")
    p.add_argument("what", nargs="?", default="all", choices=["all", *COLLECTORS])
    p.add_argument("--json", action="store_true")
    p.add_argument("--web", action="store_true", help="read saved Chrome sessions for collect cloud")
    p.set_defaults(func=cmd_collect)

    p = sub.add_parser("serve", help="serve the dashboard with background collectors")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-refresh", action="store_true", help="serve existing snapshots only")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("tui", help="run the terminal dashboard (Textual TUI)")
    p.add_argument("--tab", default="projects", choices=["projects", "agents", "machines", "quotas", "usage", "free", "prices"])
    p.add_argument("--no-refresh", action="store_true", help="show existing snapshots without background collectors")
    p.set_defaults(func=cmd_tui)

    p = sub.add_parser("prices", help="price table tools")
    p.add_argument("action", choices=["update", "sync", "validate", "lookup", "plans"],
                   help="update: parse official pricing pages into data/api_prices.json; sync: LiteLLM fallback snapshot; "
                        "plans update|validate|list: subscription plan prices in data/plan_prices.json")
    p.add_argument("model", nargs="?", help="lookup: the model; plans: update, validate or list")
    p.add_argument("--dry-run", action="store_true", help="update: show changes without writing")
    p.add_argument("--provider", action="append", help="update: only this provider (plans: vendor) (repeatable)")
    p.set_defaults(func=cmd_prices)

    p = sub.add_parser("web", help="Chat and media generation through playwright-cli with saved login profiles")
    p.add_argument("action", choices=["login", "status", "ask", "close", "tabs", "image", "video", "audio", "comic", "sessions", "read",
                                      "quota", "library", "download", "style"],
                   help="sessions/read: list AutoClaw tasks or read one; close: close this session's tab or kept-open browsers; "
                        "tabs: list open browsers and tracked per-agent tabs; "
                        "comic: Gemini Notebook Studio comic — start async or poll with --job (gemini-notebook); "
                        "quota: read the account's usage (muse, flow, gemini); "
                        "library/download: list or download Gemini or Muse Library items; "
                        "style: list, inspect, add, edit, or delete Gemini custom styles")
    p.add_argument("target", nargs="?", help="chatgpt, claude, gemini, gemini-notebook, grok, muse, flow, flow-music, zai, autoclaw, antigravity, codex-cloud, claude-code-web")
    p.add_argument("op", nargs="?", help="style: list, get, add, edit, or delete")
    p.add_argument("style_target", nargs="?", help="style: ID, URL, @handle, or name for get, edit, or delete")
    p.add_argument("--all", action="store_true")
    p.add_argument("--session", help="isolate this agent in its own tab inside the shared Chrome browser (or set AAO_WEB_SESSION)")
    p.add_argument("--force", action="store_true", help="close: force-close the shared Chrome browser even when other agent tabs are open")
    p.add_argument("--prompt")
    p.add_argument("--expect", help="regex the reply must match")
    p.add_argument("--chat", help="ask: continue a chat (id, URL or title); AutoClaw ask/read require an exact title")
    p.add_argument("--file", action="append", help="ask: attach a local file; muse media: attach video/audio/image (<=50 MiB)")
    p.add_argument("--reference", "--image", action="append", metavar="IMAGE",
                   help="video, Flow/Muse image and Muse audio: attach a local PNG, JPEG, or WebP (8 MiB each)")
    p.add_argument("--project", help="Flow: use this project ID, URL or exact title")
    p.add_argument("--model", help="Flow: model name from aao flow options")
    p.add_argument("--aspect", help="Flow/Muse: image or video aspect ratio")
    p.add_argument("--voice", help="Muse audio: generate spoken TTS MP3 directly using this voice")
    p.add_argument("--resolution", help="Flow: video resolution, e.g. 720p")
    p.add_argument("--quality", help="Flow: image quality, or an alias for video resolution")
    p.add_argument("--duration", type=int, help="Flow: video duration in seconds, where available")
    p.add_argument("--count", type=int, help="Flow: number of results, 1 to 4")
    p.add_argument("--character", dest="characters", action="append", help="Flow: attach a saved character by name (repeatable)")
    p.add_argument("--start-frame", help="Flow: project image name or media index for a video's first frame")
    p.add_argument("--end-frame", help="Flow: project image name or media index for a video's last frame")
    p.add_argument("--lyrics", help="Flow Music: lyrics to include in the song brief")
    p.add_argument("--style", help="Flow Music: style to include in the song brief; comic: visual style (default, watercolour, kawaii, fantasy); style: target ID/@handle/name")
    p.add_argument("--name", help="style: display name")
    p.add_argument("--asset", action="append", metavar="IMAGE",
                   help="style: attach a brand/style asset image like a logo or product photo (PNG, JPEG, or WebP)")
    p.add_argument("--guidelines", help="style: text instructions describing how to use the style and assets")
    p.add_argument("--guidelines-file", dest="guidelines_file",
                   help="style: upload a .md, .markdown, or .txt file as style guidelines")
    p.add_argument("--colour", "--color", action="append", dest="colours", metavar="HEX",
                   help="style: add a #RRGGBB hex colour to the palette (repeatable)")
    p.add_argument("--headline-font", dest="headline_font", help="style: font for headlines")
    p.add_argument("--paragraph-font", "--body-font", dest="paragraph_font", help="style: font for body text / paragraphs")
    p.add_argument("--accent-font", dest="accent_font", help="style: font for accents")
    p.add_argument("--clear-references", dest="clear_references", action="store_true",
                   help="style edit: remove existing reference images")
    p.add_argument("--clear-assets", dest="clear_assets", action="store_true",
                   help="style edit: remove existing asset images")
    p.add_argument("--clear-colours", "--clear-colors", dest="clear_colours", action="store_true",
                   help="style edit: remove existing palette colours")
    p.add_argument("--remove-font", dest="remove_font", action="append",
                   choices=["headlines", "paragraphs", "accent"],
                   help="style edit: remove a configured font slot (repeatable)")
    p.add_argument("--clear-fonts", dest="clear_fonts", action="store_true",
                   help="style edit: remove all configured fonts")
    p.add_argument("--yes", action="store_true", help="style delete: confirm deleting a custom style")
    p.add_argument("--comic-length", dest="comic_length",
                   choices=["one_page", "medium", "long"], help="comic: page count (default: Medium in the UI)")
    p.add_argument("--format", choices=["landscape", "portrait"], help="comic: page orientation")
    p.add_argument("--notebook", help="comic: start generation in this notebook (notebook UUID or URL)")
    p.add_argument("--job", help="comic: job id from a prior start (status; add --wait or --download)")
    p.add_argument("--list", dest="comic_list", action="store_true", help="comic: list saved jobs in state/comics/")
    p.add_argument("--wait", action="store_true", help="comic: with --notebook, block until done; with --job, wait and download")
    p.add_argument("--download", action="store_true", help="comic: with --job, download now if ready (no polling loop)")
    p.add_argument("--length", type=int, help="Flow Music: target length in seconds")
    p.add_argument("--instrumental", action="store_true", default=None, help="Flow Music: request a song without vocals")
    p.add_argument("--song", type=int, help="Flow Music: request versions and download this 1-based result")
    p.add_argument("--repo", help="ask: attach a GitHub repository or branch URL (gemini 'Import code')")
    p.add_argument("--mode", help="ask: composer mode, e.g. gemini chat|task")
    p.add_argument("--item", action="append", help="download: 1-based media index or title from Gemini library (repeatable)")
    p.add_argument("--type", choices=["all", "media", "documents"], default="all",
                   help="library: filter Gemini library items")
    p.add_argument("--limit", type=int, help="library/download: maximum items to list or download")
    p.add_argument("--timeout", type=int, help="seconds to wait (ask: 120, image/video/audio: 720, comic --wait: 1200)")
    p.add_argument("-o", "--out", default="downloads", help="image/video/audio: parent directory for saved media")
    p.add_argument("--json", action="store_true", help="print structured media, quota, AutoClaw or Antigravity results")
    p.set_defaults(func=cmd_web)

    _grok_parser(sub)

    p = sub.add_parser("chats", help="chat/session list of a web app: list, search, pin, sections/projects (groups)")
    p.add_argument("target", help="claude (chats), claude-code-web (Code sessions), chatgpt or grok (projects), gemini (notebooks), muse (chats)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--session", help="isolate this agent in its own tab inside the shared Chrome browser (or set AAO_WEB_SESSION)")
    ops = p.add_subparsers(dest="op", required=True)
    alias = {v: [k, next(p for p, g in PROJECT_ALIASES.items() if g == v), next(n for n, g in NOTEBOOK_ALIASES.items() if g == v)]
             for k, v in SECTION_ALIASES.items()}
    o = ops.add_parser("list", help="sidebar sections (Pinned, your sections, Recents) and their items")
    o.add_argument("--group", "--section", "--project", "--notebook", dest="group",
                   help="only this section (a ChatGPT project or Gemini notebook: all its chats)")
    o.add_argument("--status", help="gemini: only chats whose task state is this, e.g. 'Needs attention'")
    o = ops.add_parser("groups", aliases=alias["groups"], help="list the sections / projects (groups)")
    o.set_defaults(group=None)
    o = ops.add_parser("search", help="search chats (and artifacts, sessions, projects)")
    o.add_argument("query")
    o.add_argument("--kind", help="search filter tab, e.g. Code, Projects, Artifacts")
    for name in ("pin", "unpin"):
        ops.add_parser(name).add_argument("chat", help="id, URL or exact title")
    ops.add_parser("ungroup", aliases=alias["ungroup"], help="take it out of its section").add_argument("chat")
    o = ops.add_parser("read", help="gemini: a chat's last prompt, reply and task state")
    o.add_argument("chat")
    o.add_argument("--group", "--section", "--project", "--notebook", dest="group",
                   help="gemini: read a chat inside this notebook")
    o = ops.add_parser("attention", help="gemini: questions waiting for an answer, one chat or all waiting tasks")
    o.add_argument("chat", nargs="?")
    o = ops.add_parser("answer", help="gemini: answer a chat's question with one of its choices or free text")
    o.add_argument("chat")
    how = o.add_mutually_exclusive_group(required=True)
    how.add_argument("--choice", help="a choice's number or exact label")
    how.add_argument("--text", help="free-text reply")
    o = ops.add_parser("auto", help="gemini: click the first choice of each question, N times, waiting in between")
    o.add_argument("chat")
    o.add_argument("--times", type=int, required=True, help="how many questions to answer")
    o.add_argument("--wait", type=int, default=1800, help="seconds to wait for each question (default 1800)")
    o = ops.add_parser("download", help="gemini: list the files and links in a chat's replies, or save files")
    o.add_argument("chat")
    which = o.add_mutually_exclusive_group()
    which.add_argument("--item", action="append", help="file number (1 = newest) or part of its name (repeatable)")
    which.add_argument("--all", action="store_true", help="save every file in the chat")
    o.add_argument("-o", "--out", default="downloads", help="directory for saved files (default: downloads)")
    o = ops.add_parser("move", help="move a chat or session into a section")
    o.add_argument("chat")
    o.add_argument("group", metavar="section")
    o.add_argument("--create", action="store_true", help="create the section if it does not exist")
    o = ops.add_parser("new-group", aliases=alias["new-group"], help="create an empty section, or one holding --chat")
    o.add_argument("name")
    o.add_argument("--chat")
    o = ops.add_parser("delete-group", aliases=alias["delete-group"], help="delete a section; its items return to Recents")
    o.add_argument("name")
    o.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_chats)

    p = sub.add_parser("codex", help="Codex on chatgpt.com: threads, read, questions waiting for an answer")
    p.add_argument("--json", action="store_true")
    p.add_argument("--session", help="isolate this agent in its own tab inside the shared Chrome browser (or set AAO_WEB_SESSION)")
    p.add_argument("--timeout", type=int, default=300)
    ops = p.add_subparsers(dest="op", required=True)
    ops.add_parser("threads", help="sidebar threads and where they run")
    ops.add_parser("read", help="last prompt, reply, work time, file changes and open questions").add_argument("thread")
    o = ops.add_parser("attention", help="questions waiting for an answer (every step), one thread or all")
    o.add_argument("thread", nargs="?")
    o = ops.add_parser("answer", help="answer a thread's open question: an option, a button, or free text (never a secret)")
    o.add_argument("thread")
    g = o.add_mutually_exclusive_group(required=True)
    g.add_argument("--choice", help="option or button label, e.g. red, Next, Skip, Finish review, Dismiss")
    g.add_argument("--text", help="free-text answer (only where the question offers 'write your own response')")
    o.add_argument("--no-send", action="store_true", help="with an option: select it but do not press Send")
    o.add_argument("--step", type=int, help="step to answer (default: the one shown)")
    o = ops.add_parser("new", help="start a thread (only from the new-thread page)")
    o.add_argument("--prompt", required=True)
    o.add_argument("--env", help="environment as listed, e.g. 'Default environment', 'ai_engineer'")
    o.add_argument("--work-in", choices=["Cloud", "Remote"])
    o.add_argument("--computer", help="with --work-in Remote: the computer to run on")
    o.add_argument("--permission", choices=["Ask for approval", "Approve for me", "Full access"])
    o.add_argument("--model", help="e.g. 'GPT-6.1 Sol'")
    o.add_argument("--effort", help="e.g. Light, Medium, High")
    o.add_argument("--wait", action="store_true", help="wait for the turn to end and print the reply")
    o = ops.add_parser("send", help="follow up in a thread")
    o.add_argument("thread")
    o.add_argument("--prompt", required=True)
    o.add_argument("--wait", action="store_true")
    ops.add_parser("wait", help="wait until the thread's turn ends or a question opens").add_argument("thread")
    ops.add_parser("archive", help="archive a thread").add_argument("thread")
    p.set_defaults(func=cmd_codex)

    p = sub.add_parser("code", help="Claude Code on the web: list, read, prompt and start sessions")
    p.add_argument("--json", action="store_true")
    p.add_argument("--session", help="isolate this agent in its own tab inside the shared Chrome browser (or set AAO_WEB_SESSION)")
    p.add_argument("--timeout", type=int, default=600, help="seconds to wait for a turn (--wait, wait)")
    ops = p.add_subparsers(dest="op", required=True)
    ops.add_parser("sessions", help="sidebar sessions with status and location (pin/group: aao chats claude-code-web)")
    ops.add_parser("read", help="status, environment, repo, branch, PRs and the last reply").add_argument("session")
    ops.add_parser("wait", help="wait until the session finishes its turn").add_argument("session")
    o = ops.add_parser("send", help="send a prompt to an existing session")
    o.add_argument("session")
    o.add_argument("--prompt", required=True)
    o.add_argument("--wait", action="store_true", help="wait for the turn to finish and print the reply")
    o = ops.add_parser("new", help="start a new session")
    o.add_argument("--prompt", required=True)
    o.add_argument("--repo", help="owner/name as listed in the repository picker")
    o.add_argument("--env", help="environment name (e.g. full, Default, Auto)")
    o.add_argument("--permission", help="Auto, Accept edits or Plan")
    o.add_argument("--wait", action="store_true")
    ops.add_parser("projects", help="list Projects (beta)")
    o = ops.add_parser("project", help="a project: threads and their status, waiting/resolved counts, recent messages")
    o.add_argument("project", help="project name or id (chan_...)")
    o.add_argument("--last", type=int, default=6, help="recent messages to show")
    o = ops.add_parser("project-send", help="message a project's coordinator (it starts or routes to threads)")
    o.add_argument("project")
    o.add_argument("--prompt", required=True)
    o.add_argument("--wait", action="store_true", help="wait for the coordinator's reply")
    p.set_defaults(func=cmd_code)

    p = sub.add_parser("flow", help="Google Flow projects, characters, settings and downloads")
    p.add_argument("--json", action="store_true")
    p.add_argument("--session", help="isolate this agent in its own tab inside the shared Chrome browser (or set AAO_WEB_SESSION)")
    p.add_argument("--timeout", type=int, default=180, help="seconds to wait for a Flow result")
    ops = p.add_subparsers(dest="op", required=True)
    ops.add_parser("status", help="is the Google login still good for Flow")
    ops.add_parser("projects", help="list projects")
    o = ops.add_parser("new", help="create an empty project (free)")
    o.add_argument("--title")
    for action, description in (("new-character", "create a reusable character in a Flow project"),
                                ("edit-character", "update a saved Flow character")):
        creating = action == "new-character"
        o = ops.add_parser(action, help=description)
        o.add_argument("project", help="project ID, URL or exact title")
        if not creating:
            o.add_argument("character", help="character ID, editor URL or exact name")
        o.add_argument("--name", required=creating, help="character name")
        face = o.add_mutually_exclusive_group(required=creating)
        face.add_argument("--face-prompt", "--prompt", help="describe the face to generate (may use Flow credits)")
        face.add_argument("--face-image", "--image", help="local face reference image")
        body = o.add_mutually_exclusive_group()
        body.add_argument("--body-prompt", help="describe the full-body reference to generate (may use Flow credits)")
        body.add_argument("--body-image", help="local full-body reference image")
        o.add_argument("--info", help="character personality or background")
        o.add_argument("--voice", help="Flow voice name, or base preset for a custom voice")
        o.add_argument("--voice-description", help="custom voice performance, such as accent, tone and delivery")
        o.add_argument("--voice-name", help="name of the custom voice (defaults to the character name plus Voice)")
    o = ops.add_parser("read-character", help="retrieve a saved character and available reference image URLs")
    o.add_argument("project", help="project ID, URL or exact title")
    o.add_argument("character", help="character ID, editor URL or exact name")
    o = ops.add_parser("characters", help="list a project's saved characters")
    o.add_argument("project")
    o = ops.add_parser("add-to-scene", help="append a project video to a named scene")
    o.add_argument("project")
    o.add_argument("media", help="video index or exact title")
    o.add_argument("scene", help="exact name, or 'New scene'")
    o = ops.add_parser("save-frame", help="save a still from a video or scene to the project")
    o.add_argument("project")
    o.add_argument("media", help="video or scene index or exact title")
    o.add_argument("--clip", type=int, default=1, help="1-based clip within the scene")
    o.add_argument("--at", type=float, default=0, help="position as a percentage through the clip, from 0 to under 100")
    o = ops.add_parser("extend", help="extend a video or scene in Scenebuilder (spends credits)")
    o.add_argument("project")
    o.add_argument("media", help="video or scene index or exact title")
    o.add_argument("--prompt", required=True, help="describe what happens next")
    o = ops.add_parser("read", help="media in a project, newest first")
    o.add_argument("project", help="id, URL or exact title")
    o.add_argument("--type", choices=["video", "image", "scene", "character", "collection"], help="only this media type")
    o = ops.add_parser("download", help="save one media (original size is free; --quality 1080p/4k spend credits)")
    o.add_argument("project")
    o.add_argument("media", help="index from `read` or exact media name")
    o.add_argument("--to", default="temp/flow", help="folder to save into")
    o.add_argument("--quality", default="original", choices=["original", "gif", "1080p", "4k"])
    o = ops.add_parser("upload", help="upload reference images/videos into a project (free)")
    o.add_argument("project")
    o.add_argument("files", nargs="+", help="local image or video files")
    o = ops.add_parser("options", help="read live Image and Video settings and model choices")
    o.add_argument("--project", help="project to open (default: the first one)")
    o = ops.add_parser("delete", help="delete a project permanently")
    o.add_argument("project")
    o.add_argument("--yes", action="store_true", help="required: the clips, ingredients and prompts are gone for good")
    p.set_defaults(func=cmd_flow)

    p = sub.add_parser(
        "media-serve", help="serve AAO media jobs on 127.0.0.1:8771",
        description="Serve ArtCraft jobs. Set AAO_CRAFT_AI_TOKEN to enable the Craft AI media bridge.",
    )
    p.set_defaults(func=cmd_media_serve)

    p = sub.add_parser("config", help="config.json: create it, migrate an old .env, validate, show where it is")
    ops = p.add_subparsers(dest="op", required=True)
    o = ops.add_parser("init", help="write a starter config.json: this computer, its CLIs, herdr's saved machines")
    o.add_argument("--force", action="store_true", help="overwrite an existing config.json")
    o = ops.add_parser("migrate", help="convert an old .env into config.json")
    o.add_argument("--env", default=".env", help="the .env file to convert (default: .env in the repo)")
    o.add_argument("--force", action="store_true", help="overwrite an existing config.json")
    ops.add_parser("validate", help="check config.json: structure, hosts, accounts, e2e modes")
    ops.add_parser("path", help="print where config.json is read from")
    p.set_defaults(func=cmd_config)

    p = sub.add_parser("accounts", help="list configured accounts, validate config.json, pick the next account")
    p.add_argument("--agent", help="show which account would be used next for this agent")
    p.add_argument("--host", default="local")
    p.set_defaults(func=cmd_accounts)

    p = sub.add_parser("projects", help="managed projects (projects/*.json): list, validate, sync repo tree, set up the GitHub Project")
    ops = p.add_subparsers(dest="op", required=True)
    ops.add_parser("list", help="configured projects, their GitHub Project and owned repos")
    ops.add_parser("validate", help="check every projects/*.json")
    o = ops.add_parser("sync", help="rebuild a config's repo tree from the live .gitmodules on GitHub")
    o.add_argument("project", help="project id (file name without .json)")
    o.add_argument("--dry-run", action="store_true")
    o = ops.add_parser("setup", help="create or complete the GitHub Project: fields, labels, linked repos, every issue added")
    o.add_argument("project")
    o.add_argument("--dry-run", action="store_true", help="print what would change")
    ops.add_parser("status", help="live item counts by Status").add_argument("project")
    p.set_defaults(func=cmd_projects)

    p = sub.add_parser("free-tokens", help="free token list tools")
    p.add_argument("action", choices=["validate"])
    p.set_defaults(func=cmd_free_tokens)

    json_flag = argparse.ArgumentParser(add_help=False)
    json_flag.add_argument("--json", action="store_true")

    p = sub.add_parser("agents", help="list, read, control, and launch running herdr agents", parents=[json_flag])
    ops = p.add_subparsers(dest="op", required=True)
    o = ops.add_parser("list", help="list running agents across local, SSH and cloud machines", parents=[json_flag])
    o.add_argument("--machine", help="filter to one machine (local, cloud or SSH label)")
    o.add_argument("--hide", action="append", default=[], choices=["status", "machine", "name", "agent", "cwd", "title"])
    o.add_argument("--sort", choices=["status", "machine", "name", "agent", "cwd", "title"])
    o.add_argument("--desc", action="store_true", help="sort descending")
    o = ops.add_parser("read", help="tail output from a running agent", parents=[json_flag])
    o.add_argument("target", help="agent name or pane id")
    o.add_argument("--machine", help="machine label (default: local)")
    o.add_argument("--lines", type=int, default=120)
    o.add_argument("--source", default="recent-unwrapped")
    o = ops.add_parser("send", help="send a prompt or keystrokes to one or more running agents", parents=[json_flag])
    o.add_argument("target", help="agent name/pane id (or comma-separated list, optionally machine:target)")
    o.add_argument("text", help="prompt text or space-separated keys when --keys is set")
    o.add_argument("--also", action="append", help="additional target (name or machine:name), repeatable")
    o.add_argument("--machine", help="machine label (default: local)")
    o.add_argument("--keys", action="store_true", help="send as key names instead of prompt text")
    o = ops.add_parser("stop", help="stop or kill a running agent", parents=[json_flag])
    o.add_argument("target", help="agent name or pane id")
    o.add_argument("--machine", help="machine label (default: local)")
    o.add_argument("--kill", action="store_true", help="force kill and close workspace if provided")
    o.add_argument("--workspace", help="workspace id to close")
    o = ops.add_parser("launch", help="launch a new coding agent into herdr", parents=[json_flag])
    o.add_argument("--agent", required=True, help="agent id with herdr_kind in agents.json")
    o.add_argument("--machine", default="local", help="target machine (local, cloud or SSH label)")
    o.add_argument("--repo", help="owner/name to resolve checkout path from workspace/project-location.json")
    o.add_argument("--cwd", help="explicit working directory override")
    o.add_argument("--branch", help="optional git worktree branch to create")
    o.add_argument("--account", help="account id or 'auto'")
    o.add_argument("--issue", help="optional GitHub issue reference")
    o.add_argument("--prompt", help="initial prompt to send once idle")
    o.add_argument("--permission", choices=["auto", "yolo"])
    o.add_argument("--model")
    o.add_argument("--name", help="custom herdr agent/workspace label")
    for command in ("questions", "answer"):
        o = ops.add_parser(command, parents=[json_flag], help="inspect questions or submit a reviewed answer set")
        o.add_argument("target", help="agent name, pane or provider:session-id")
        o.add_argument("--machine", default="local")
        if command == "answer":
            o.add_argument("--revision", required=True, help="revision from agents questions")
            o.add_argument("--answers", required=True, type=json.loads, help="JSON array of zero-based choice indexes or text")
    o = ops.add_parser("auto-approve", parents=[json_flag],
                       help="toggle or run auto-click Yes for 'do you want to run this command?' prompts")
    o.add_argument("target", help="agent name, pane or provider:session-id")
    o.add_argument("--machine", default="local")
    g = o.add_mutually_exclusive_group()
    g.add_argument("--on", action="store_true", help="enable auto-approve Yes for this agent")
    g.add_argument("--off", action="store_true", help="disable auto-approve Yes for this agent")
    o.add_argument("--check", action="store_true", help="immediately check once and click Yes if prompted to run a command")
    o = ops.add_parser("console", help="read and send to an existing cloud session")
    o.add_argument("target", help="provider:session-id")
    o = ops.add_parser("open-cloud", help="open a cloud session in herdr workspace aao-cloud-agents",
                       parents=[json_flag])
    o.add_argument("provider", choices=["codex", "claude", "kiro", "antigravity"])
    o.add_argument("id", nargs="?", default="", help="cloud session ID")
    o.add_argument("--title", help="tab label")
    o.add_argument("--url", help="session URL (Claude Code attach)")
    p.set_defaults(func=cmd_agents)

    p = sub.add_parser("schedules", help="recurring prompts sent into running herdr agents", parents=[json_flag])
    ops = p.add_subparsers(dest="op", required=True)
    ops.add_parser("list", help="list scheduled prompts", parents=[json_flag])
    o = ops.add_parser("add", help="schedule a prompt into running agents (never launches one)", parents=[json_flag])
    o.add_argument("--prompt", required=True)
    o.add_argument("--to", action="append", required=True, metavar="MACHINE:AGENT",
                   help="running agent to send to, by herdr name or pane (local:w8:pB); repeat for several")
    o.add_argument("--after", type=int, help="send once after N minutes")
    o.add_argument("--at", help="send once at local YYYY-MM-DDTHH:MM or an ISO date-time with offset")
    o.add_argument("--wait-for-idle", action="store_true", help="send once when idle, optionally after --at or --after")
    o.add_argument("--every", type=int, help="interval in minutes")
    o.add_argument("--cron", help="5-field cron expression in this computer's local time")
    o.add_argument("--only-when-idle", action="store_true", help="skip an agent that is busy at that moment")
    o.add_argument("--name")
    ops.add_parser("pause", help="pause a schedule", parents=[json_flag]).add_argument("id")
    ops.add_parser("resume", help="resume a paused schedule", parents=[json_flag]).add_argument("id")
    ops.add_parser("run", help="run a schedule immediately", parents=[json_flag]).add_argument("id")
    ops.add_parser("delete", help="delete a schedule", parents=[json_flag]).add_argument("id")
    ops.add_parser("tick", help="run any due schedules now", parents=[json_flag])
    p.set_defaults(func=cmd_schedules)

    args = parser.parse_args(argv)
    # Windows consoles default to a legacy code page; page text has "·", "—", emoji
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if args.command != "config":
        _first_run_notice()
    session_name = getattr(args, "session", None)
    if session_name:
        from orchestrator import web
        try:
            with web.use_session(session_name):
                return args.func(args) or 0
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    return args.func(args) or 0


def _first_run_notice():
    """No config.json yet: say how to make one (defaults are used meanwhile)."""
    from orchestrator.config import CONFIG_PATH

    if CONFIG_PATH.is_file():
        return
    old = ROOT / ".env"
    how = ("uv run aao config migrate   (converts your old .env)" if old.is_file()
           else "uv run aao config init")
    print(f"aao: no {CONFIG_PATH.name} yet, so defaults are used. Create it with: {how}\n"
          "     Walkthrough for you or your coding agent: spec/config.md", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
