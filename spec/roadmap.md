# Roadmap & implementation status

Living inventory of what is implemented in `any-agent-orchestrator` (`aao`) today and what is still planned or incomplete. Keep this file current when features ship or gaps close.

---

## 1. Dashboard, TUI, and CLI (`aao serve`, `aao tui`, `aao` CLI)

Per [AGENTS.md](../AGENTS.md#rules), every dashboard feature must maintain feature parity across all three surfaces: **Web GUI** (`dashboard/index.html` + `src/orchestrator/server.py`), **Terminal TUI** (`src/orchestrator/tui.py`), and **CLI** (`src/orchestrator/cli.py`).

### Implemented

| Area | Web GUI (`aao serve`) | Terminal TUI (`aao tui`) | CLI (`aao`) |
| --- | --- | --- | --- |
| **Projects** | GitHub Project links, parent/submodule/external tree, per-repo `machine`/`path` checkouts (`workspace/project-location.json`), config warnings | Same tree + `machine`/`path` checkouts (`1` key) | `aao projects list \| validate \| sync \| setup \| status` |
| **Agents** | **Live running `herdr` agents** (list, log tail, send prompt, stop/kill), **launch new agent into `herdr`** (machine, repo/`workspace/project-location.json`, worktree, account, issue, prompt), **scheduled prompts into running agents** (one-off delay or local date and time with optional wait until idle, repeat every N minutes or local-time cron with optional idle-only delivery, pause/resume, run now, delete), **Open in herdr** for Codex/Claude/Kiro cloud sessions in workspace `aao-cloud-agents` (reuses a live session) | Live running agents & schedules tables + `l` launch, `a` agent control, `s` schedule, `o` open cloud modals (`2` key) | `aao agents list\|read\|send\|stop\|launch\|open-cloud`, `aao schedules list\|add\|pause\|resume\|run\|delete\|tick` |
| **Machines** | Local + SSH (`herdr` + `probe.py`) CPU/RAM/disk/GPU meters | Same grouped view + meters (`3` key) | `aao collect machines [--json]` |
| **Quotas** | Next-resets strip with per-week unused plan value, CLI `/usage` & `/status` screens, Copilot entitlement API, `quota-cli`, Codex logs, web quotas (Muse, Flow, Gemini), burn-rate projection | Same next-resets summary table, window bars, and warnings (`4` key) | `aao collect quotas [--json]`, `aao accounts`, `aao web quota muse\|flow\|gemini` |
| **Tokens & cost** | 7/30/90d + machine/agent/cache filters, daily token/cost charts, by-model and session tables, Kiro credits | Summary tiles, `d` range toggle (7/30/90d), by-model and session tables (`5` key) | `aao collect usage [--json]` |
| **Free tokens** | `data/free_tokens.json` table + 36 h stale badge | Same table (`6` key) | `aao free-tokens validate` |
| **Price** | `data/api_prices.json` + `data/plan_prices.json` tables | Same tables (`7` key) | `aao prices update \| sync \| validate \| lookup \| plans` |

### Not yet implemented (Orchestration & advanced fleet control)

- **Automated GitHub Project dispatch loop:** `aao dispatch` CLI/daemon to continuously claim ready GitHub Project issues and route them to `cli`, `web`, or `cloud` workers (building on `dispatch.py`).
- **Live streaming logs / attach:** `aao agents read` and the Web/TUI log viewer poll or reload on demand; continuous streaming follow (`--follow`) is not implemented yet.

---

## 2. Coding agent control via `herdr` (`agents.json` + `drivers.py`)

`agents.json` is the single source of truth for supported CLI coding agents. `drivers.py` drives interactive sessions through `herdr` (`herdr`, `herdr-agent`, `herdr-remote` modes) and one-shot headless runs (`native`, `docker`, `ssh`). `dispatch.py` requires `herdr_kind` for `cli`-channel workers.

### Currently supported in `herdr` (`herdr_kind` configured)

| Agent ID | Name | Binary | `herdr_kind` | Headless | Quota screen | Multi-account (`account`) |
| --- | --- | --- | --- | --- | --- | --- |
| `claude` | Claude Code | `claude` | `claude` | `claude -p` (verified) | `/usage` | `CLAUDE_CONFIG_DIR` |
| `codex` | OpenAI Codex CLI | `codex` | `codex` | `codex exec` (verified) | `/status` | `CODEX_HOME` |
| `cursor` | Cursor Agent CLI | `agent` | `cursor` | `agent -p` (verified) | `/usage` | `CURSOR_API_KEY` |
| `copilot` | GitHub Copilot CLI | `copilot` | `copilot` | `copilot -p` (verified) | GitHub entitlement API | `COPILOT_HOME` (unverified) |
| `kiro` | Kiro CLI | `kiro-cli` | `kiro` | `kiro-cli chat --no-interactive` (verified) | `/usage` | Default login only |
| `antigravity` | Google Antigravity CLI | `agy` | `agy` | `agy -p` (verified) | `/usage` | Default login only |
| `grok` | Grok Build CLI | `grok` | `grok` | `grok -p` (verified) | `grok usage --json` | `GROK_HOME` |
| `opencode` | OpenCode CLI | `opencode` | `opencode` | `opencode run` (verified) | — | `XDG_DATA_HOME` (unverified) |
| `pi` | Pi CLI | `pi` | `pi` | `pi -p` (unverified) | — | Default login only |

### In `agents.json` without `herdr` agent control (`herdr_kind: null`)

| Agent ID | Name | Binary | Headless | Notes / Not yet implemented |
| --- | --- | --- | --- | --- |
| `zcode` | ZCode CLI | `zcode` | `zcode run` (verified) | No `herdr_kind`; `ZAI_API_KEY` account switching unverified; quotas read via Z.ai Coding Plan API (`quotas.collect_zai_accounts`) |
| `hermes` | Hermes Agent | `hermes` | `hermes chat -q` (verified) | No `herdr_kind`; uses `-p {profile}` accounts; no quota screen |
| `kilo` | Kilo CLI | `kilo` | `kilo run` (verified) | No `herdr_kind`; `XDG_DATA_HOME` account switching unverified; no quota screen |
| `muse` | Muse Code CLI | `muse` | `muse exec` (verified) | No `herdr_kind`; CLI quota screen not wired (web quota via `aao web quota muse`) |
| `herdr` | herdr | `herdr` | — | Terminal workspace manager itself (Linux/macOS install; Windows entry is `null`) |

---

## 3. Web CLI support (`playwright-cli` + `aao` web commands)

All implemented web drivers use `playwright-cli` with persistent profiles (`~/.aao/browser-profiles/<login>`). See [spec/web_interfaces.md](web_interfaces.md) for recipes and selectors.

### Implemented vs. not yet implemented by target

| Target | Implemented | Not yet implemented |
| --- | --- | --- |
| **Grok** (`grok.com`) | `aao web login\|status\|ask\|image\|video\|audio\|close grok`; `aao chats grok` (list, projects, search, pin/unpin, move, new/delete project); `aao grok` (chat, image, video, library, template list/show/run, draw, canvas, reference list/new/edit/delete, `attach --config` CDP, `serve`/`mcp` via `grok-api` extra) | Grok bot management (`bots` sidebar items); web quota reader via `playwright-cli` (relies on optional `quota-cli`) |
| **ChatGPT** (`chatgpt.com`) | `aao web login\|status\|ask\|image\|close chatgpt`; `aao chats chatgpt` (list, projects, search, pin/unpin, move, new/delete project) | Web quota reader (`aao web quota chatgpt`; uses Codex CLI `/status` and logs instead) |
| **Codex on the web** (`chatgpt.com`, Codex mode) | `aao codex` (`threads`, `read`, `attention`, `answer`, `new`, `send`, `wait`, `archive`) | Cloud-VM checkout auto-discovery into `workspace/project-location.json` |
| **Claude web** (`claude.ai`) | `aao web login\|status\|ask\|close claude`; `aao chats claude` (list, sections, search, pin/unpin, move, new/delete section) | Web quota reader (`aao web quota claude`; uses Claude Code CLI `/usage` instead); Claude in Chrome native extension driver |
| **Claude Code on the web** (`claude.ai/code`) | `aao code` (`sessions`, `read`, `send`, `new`, `wait`, `projects`, `project`, `project-send`); `aao chats claude-code-web` (pin, sections) | Claude in Chrome native extension driver |
| **Gemini** (`gemini.google.com`) | `aao web login\|status\|ask\|image\|video\|library\|download\|quota\|close gemini`; `aao web style gemini` (list, get, add, edit, delete custom styles) (`--mode chat\|task`, `--file`, `--repo` GitHub import); `aao chats gemini` (list, notebooks, `--status`, search, read, `attention`, `answer`, `auto`, `download` (files in replies), pin/unpin, move, new/delete notebook) | Scriptable folder upload (browser folder picker cannot be automated; zip and pass `--file`) |
| **Gemini Notebook** (`notebook.google.com`) | `aao web login\|status\|close gemini-notebook` (Gemini profile); async comics: `start` (`--notebook`), `status` (`--job`), `wait`/`download` (`--job --wait\|--download`) | Other Studio types (audio overview, slides, infographic, …) not scripted yet |
| **Google Flow** (`flow.google.com`) | `aao web login\|status\|image\|video\|quota\|close flow`; `aao flow` (`status`, `projects`, `new`, `read`, `download`, `upload`, `options`, `delete`, `characters`, `read-character`, `add-to-scene`, `save-frame`, `extend`) | — |
| **Google Flow Music** (`flowmusic.app`) | `aao web login\|status\|audio\|close flow-music` (`--lyrics`, `--style`, `--length`, `--instrumental`, `--song`) | Song library listing / history management |
| **Muse** (`muse.ai`) | `aao web login\|status\|image\|video\|audio\|library\|download\|quota\|close muse` (multi-reference images, `--file`, `--aspect`, `--voice` TTS); `aao chats muse` (`list`, `search`, `read`); `aao media-serve` ArtCraft/Craft AI bridge | Structured assistant-turn / completion selectors for `aao web ask muse`; chat pin/folder management (`pin`, `unpin`, `move`) |
| **AutoClaw** (`autoclaw-remote-web.z.ai`) | `aao web login\|status\|sessions\|read\|ask\|close autoclaw` | Automated pairing/approval or creating brand-new Zwork sessions from CLI |
| **Google Antigravity Web** (`antigravity.google.com`) | `aao web login\|status\|ask\|tabs\|close antigravity`. `ask` sends prompts to a standalone Remote Agent or continues a cloud conversation by URL or UUID. | Cloud project management, connected computers, and approval actions |
| **Z.ai** (`chat.z.ai`) | `aao web login\|status\|close zai` | Scripted chat turns (`aao web ask zai` structured selectors); chat list/management (`aao chats zai`) |

### Unimplemented channels

- **Claude in Chrome extension:** Not integrated in AAO (`playwright-cli` handles `claude` and `claude-code-web` instead).
- **Native desktop apps (`computer-use`):** No desktop automation driver is implemented in `src/orchestrator/`.

---

## 4. Orchestration, GitHub Projects & Coordination

- **Implemented:** `projects/*.json` validation, `.gitmodules` recursive sync (`aao projects sync`), idempotent GitHub Project v2 setup (`aao projects setup`), `workspace/project-location.json` per-repo `machine`/`path` tracking, `mailbox/` protocol specs, and `dispatch.py` worker selection / `herdr` worktree launch / claim-comment primitives.
- **Not yet implemented:**
  - `aao dispatch` CLI command and automated ready-queue polling loop (the orchestration plugin that continuously assigns GitHub Project issues to CLI, web, and cloud workers).
  - Automated mailbox (`Dropbox`/`Box`) polling and agent-to-agent handoff routing.
  - Automated GitHub Project drift audit (`spec/github_project.md#drift-audit`) and milestone/release automation.
