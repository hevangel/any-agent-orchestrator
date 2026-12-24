# Machines: where agents run

Three classes, collected by `src/orchestrator/machines.py` and shown on the dashboard's Machines tab.

| Class | What it is | Resources | Agents | Dispatch |
| --- | --- | --- | --- | --- |
| `local` | this computer | probe in-process (psutil) | `herdr agent list` | `herdr pane split` / `herdr agent start` |
| `ssh` | a machine saved in herdr, or a `hosts` entry in `config.json` | stdlib probe piped over SSH | `herdr --machine <label> agent list` (herdr machines only) | `herdr --machine <label> ...` |
| `cloud` | an agent hosted by an AI lab | none (not ours to measure) | the provider's task list | the provider's CLI or API |

## SSH machines (herdr and `config.json`)

Remote machines come from two places, merged by `machines.ssh_machines()`:

1. **herdr**: `herdr machine list --json` gives each saved machine's `label` and SSH `target`. Add one with `herdr machine add <ssh-target>`, check with `herdr machine status`. herdr needs its own matching build at `~/.local/bin/herdr` on the remote; without an interactive terminal `herdr machine add` will not install it, so install that build first (the `preview.json` / `latest.json` asset on herdr.dev, checksum-verified) and then add the machine.
2. **`config.json`**: every `hosts.<label>` entry, with its `ssh` value as the target ([config.md](config.md)). A host whose SSH target or label matches a herdr machine is shown once, as the herdr machine. Others are probed over SSH too.

Each `ssh` machine carries `herdr_supported`: true for herdr machines and for `config.json` hosts that set `herdr`, false otherwise. Only supported machines are asked for herdr agents; the dashboard and TUI tag each SSH card `herdr` or `no herdr`. List a machine herdr cannot run on (herdr has no FreeBSD build, for example) in `config.json` without `herdr`, so its CPU, RAM and disks still appear.

- Every herdr command takes `--machine <label>`; the remote herdr server runs there, and herdr does not need to be on the remote's non-interactive PATH.
- Resource and usage collection use plain `ssh -o BatchMode=yes <target> python3 -` with the probe/scanner source on stdin, so the remote needs only Python 3 and key-based SSH, nothing installed.
- The usage scanner keeps its incremental cache on the remote (`~/.cache/aao/usage_scan.json`).
- Repositories, credentials and agent CLIs must exist on the remote; paths differ per OS (`B:\repo` vs `/home/u/repo`), so dispatch uses the remote's own paths.

**GPUs** (`probe.gpus()`, field `gpus`, empty when there is none): NVIDIA through `nvidia-smi` on any OS (load, VRAM, temperature, power, driver); on Linux every `/sys/class/drm/cardN` with its `lspci` name, plus load and VRAM where the driver exposes them (amdgpu); on Windows other adapters from `Win32_VideoController` (name, driver; VRAM only below its 4 GiB reporting cap); on macOS `system_profiler` names. Integrated GPUs usually report a name only. The AMD sysfs and macOS paths are untested.

**Choosing a machine** for new work: prefer a machine that already has the repo and the agent's login, then the most available RAM and lowest load (each agent process uses roughly 0.5–2 GB), then the fewest busy herdr agents.

## Permission mode and startup screens

All herdr control is a deterministic procedure in `src/orchestrator/drivers.py`: fixed herdr command sequences, never a model deciding what to type.

- `AAO_PERMISSION_MODE=auto` (default) launches each CLI in its own automatic-approval mode; `yolo` skips all permission checks. The flags per CLI are in `agents.json` `permission` (Claude `--permission-mode auto` / `--dangerously-skip-permissions`, Codex `--approve-for-me` / `--dangerously-bypass-approvals-and-sandbox`, Cursor `--auto-review --trust` / `--yolo --trust`, Copilot `--allow-all-tools --trust-folder` / `--yolo`, Grok `--permission-mode auto` / `--always-approve`, Kiro, Antigravity, OpenCode, Kilo, Hermes). They apply to one-shot runs and to interactive starts.
- CLIs with a trust flag (Cursor, Copilot, Kiro) trust the folder through it. Claude and Codex have none, so an interactive start runs `start_interactive`: read the visible screen, match it against `startup_forms` by literal text, send that form's keys (`herdr pane send-keys`), poll `herdr agent get` until idle, repeat up to 4 times. Known forms: Claude folder trust (down, enter), Codex update notice (esc: updates belong to `update_agents.sh`), Grok folder trust (`y`). herdr 0.9.4 reports Grok Build 2.0 as `idle` while its trust dialog is up, so after any successful start `answer_visible_forms` reads the screen once more and answers a form still showing; with `AAO_TRUST_FOLDERS=0` that start fails instead.
- **Busy markers.** herdr 0.9.4 never reports Grok Build 2.0 as `working`. `agents.json` `busy_markers` lists literal screen text shown only mid-turn (Grok: `Ctrl+c:cancel` in the footer). For such an agent the herdr-agent driver submits the prompt without `--wait` and follows the turn on screen (`wait_screen_settled`), and `fleet.list_agents` (Agents tab, `aao agents list`, idle-only schedules) and dispatch polling report `working` while a marker shows (`drivers.screen_status`, one pane read per such agent).
- **Grok and Cursor's `agent` name.** Grok's installer also creates an `agent` command, Cursor's binary name. On Linux/macOS it re-points `~/.local/bin/agent`, so the `agents.json` install command restores the previous link afterwards; on Windows it puts `agent.exe` in `%USERPROFILE%\.grok\bin`, appended to PATH after Cursor's folder. A Grok installed through Cursor's channel switch (`cursor-agent update --channel grok`) runs as `agent-host.exe` behind `grok.cmd`/`grok.ps1` shims, which herdr does not detect as `grok`; use the official installer for herdr control. `AAO_TRUST_FOLDERS=0` stops answering trust screens. An unknown screen fails with its text; add it to `startup_forms` with its literal marker and keys.
- If herdr reports a prompt as stalled (typed but no working state seen), the driver presses Enter once only when the prompt is still visible in the input box, then waits for idle.

## Accounts: several logins per CLI

`config.json` `accounts` lists every subscription and API-key account (agent, plan, tier, home, secret_env, hosts, priority, monthly cost; [config.md](config.md)). An API-key account names the environment variable holding its key; the key itself never goes in the file. Each CLI's way of switching accounts is recorded in `agents.json` under `account`:

| Mechanism | CLIs | How |
| --- | --- | --- |
| credential directory | claude (`CLAUDE_CONFIG_DIR`), codex (`CODEX_HOME`), grok (`GROK_HOME`), opencode / kilo (`XDG_DATA_HOME`, unverified), copilot (`COPILOT_HOME`, unverified) | `HOME=~/.claude-work`; log that account in once with the variable set |
| API key from a named variable | cursor (`CURSOR_API_KEY`), zcode (`ZAI_API_KEY`, unverified) | `SECRET_ENV=CURSOR_KEY_2`, never the key itself |
| arguments | hermes (`-p <profile>`) | `HOME=<profile name>` |
| none known | kiro, antigravity, pi, muse | only the default login |

`accounts.choose(agent, host)` (CLI: `uv run aao accounts --agent claude --host local`) picks the next account: any account with a quota window under 10% remaining goes last; then free before paid before API-billed, then `PRIORITY`, then the most quota left. Quotas are read per account from each CLI's own quota screen, launched with that account's home through `accounts.launch_spec`. Every driver mode launches through `accounts.launch_spec`, so the e2e tests exercise each account the way dispatch will. Token-usage rows are not yet split by account.

## Cloud agents (AI labs)

Manual cloud refresh checks failed Claude sessions, idle Codex cloud threads and visible Antigravity cloud conversations for explicit provider error banners in temporary background tabs. The check can take several seconds per session. Codex and Kiro CLI listings also supply structured status and error fields when available. The Agents page, TUI and CLI show the reported limit in State and include reset text when supplied. This describes the session's last error. It does not establish whether the account is still blocked. Missing evidence leaves the original state unchanged. Scheduled collection reuses cached browser results and never opens session pages.

Hosted agents run in the provider's VM against a GitHub repo and deliver a diff or PR. They have no CPU/RAM we can see; what matters is session state and the plan quota they consume (Quotas tab). The `cloud` collector (`aao collect cloud`, every 2 min in `aao serve`, `state/cloud.json`) lists them on the **Agents** tab, in Running Agents alongside herdr agents. Manual Refresh reads the three browser lists before collecting CLI results.

| Provider | List / status | Start / follow up | Notes |
| --- | --- | --- | --- |
| Antigravity cloud | Hosted conversations visible in the Remote Agents sidebar, cached in `state/antigravity_cloud.json`. Machine Remote Control rows are excluded. | Open the browser link or use `aao web ask antigravity --chat <uuid> --prompt "<text>"` | Saved Gemini Chrome profile. Running state unavailable. |
| Codex cloud | Two lists, merged. Legacy Codex Cloud tasks: `codex cloud list --json --limit 20`, `codex cloud status <id>`. **Cloud threads** of the Codex app and chatgpt.com (host `durable`, environments `asenvcfg_…`) are not returned by `codex cloud list` (verified with codex-cli 0.172.0) and no CLI command lists them: they come from the chatgpt.com Codex sidebar through the saved browser login (`aao codex threads`, **Read chatgpt.com** on the card, or `c` in the TUI, using a saved Chrome login), cached in `state/codex_cloud.json`; never read on a timer. Their state is `active` or `idle` (the sidebar shows nothing finer) | `codex cloud exec --env <ENV_ID> "<task>"`; `codex cloud diff/apply <id>`; new cloud thread: `aao codex new --work-in Cloud --prompt "<task>"`, follow up: `aao codex send <thread> --prompt ".."` | needs a Codex environment configured on chatgpt.com/codex |
| Claude Code cloud | **The `claude` CLI cannot list cloud sessions.** `claude agents --json` shows only local sessions, and `claude --resume` only this machine's history. The list comes from the claude.ai/code sidebar through the saved browser login (`aao code sessions`, or **Read claude.ai** on the card, which reads the saved login), cached in `state/claude_cloud.json`; it is never read on a timer | `claude --cloud "<task>"` (new), `claude -p "<msg>" --cloud <id>` (follow-up; prints `{ok, session_id, url}` with `--output-format json` and does not wait for the reply), `claude --teleport <id>` (pull a local copy; needs a clean checkout of the same repo) | Pro/Max/Team/Enterprise via `claude auth login`; push the branch first; the sidebar has no status for most sessions |
| Kiro cloud sessions | `kiro-cli chat --list-sessions --format json`: one envelope per directory, cloud sessions are account-wide with `executionTarget: "cloud-sandbox"`, `sessionId`, `title`, `status`, `updatedAt`; each links to Kiro Web at `https://app.kiro.dev/session/<sessionId>` (EU profiles: set `AAO_KIRO_WEB=https://eu-central-1.app.kiro.dev`) (verified with kiro-cli 3.7.1; the JSON form is in `--help`, not in the web docs) | `kiro-cli chat --v3 --no-interactive --cloud --repo owner/repo "<task>"` (new), `kiro-cli chat --v3 --no-interactive --cloud --resume "<msg>"` (newest cloud session), `--resume-id <id>` (a given session; the docs do not show it with `--no-interactive`), `kiro-cli chat --sessions` (dashboard) | Pro, Pro+, Pro Max or Power plan; up to 10 cloud sessions at once; Autopilot/Autonomous only; `/chat save` and `/chat load` do not work in cloud sessions |

### Running Agents controls

The web and terminal tables put the linked session name under Name, the provider under Agent, and any known repositories under Dir/Repo. Cloud Title stays empty. The provider's latest session status may be cached. Refresh cloud (TUI `c`, CLI `uv run aao collect cloud --web`) uses headless Chrome by default. If the signed-in profile is already in use, AAO reads a temporary background tab and leaves the browser open. Refresh does not fall back to a foreground tab or open an interactive login. A provider may mark opened sessions as read. For a verification challenge, open the saved login with `uv run aao web login claude-code-web` or `uv run aao web login codex-cloud`, complete verification manually, and refresh while the profile is still open. The table shows web read times. A failed Codex sidebar read retains the previous list.

- Launch with Machine set to cloud, a provider, and a prompt. For example, `uv run aao agents launch --machine cloud --agent kiro --repo owner/name --prompt "Review the build"`. Claude uses `--cloud` in a local checkout, Kiro uses its cloud sandbox (tools run without approval), Codex uses Work in Cloud and the default environment, and Antigravity uses Remote with No Project and Request Review. Refresh the cloud list after launching.
- Find targets with `uv run aao agents list --machine cloud`. Use `uv run aao agents send --machine cloud claude:session_ID "Review results"` or `uv run aao schedules add --to cloud:claude:session_ID --every 60 --only-when-idle --prompt "Check progress"`. Substitute the full provider and session ID. Cloud schedules address existing sessions and can spend subscription quota. Kiro may open a local attachment. Idle-only dispatch checks live state and skips unknown or busy sessions.
- Log reads the session page or Kiro attachment. Stop uses the provider's visible Stop button, or stops the local Kiro attachment. Kill closes only an attached local Claude or Kiro client and never deletes the cloud session. Providers expose no general forced termination operation. The CLI equivalents are `agents read` and `agents stop [--kill]` with `--machine cloud` and the provider-qualified ID.

GitHub Copilot's coding agent and Cursor's cloud agents are no longer listed.

**Open in herdr** (a button on every session row; `fleet.open_cloud_session`, `POST /api/cloud/open`, `aao agents open-cloud`, TUI `o`) opens the session in a tab of the local herdr workspace `aao-cloud-agents`, which is created on first use. A workspace labelled `cloud` is not reused. The tab starts in the home folder, since a cloud session does not use the local folder. Kiro and Claude Code start through `herdr agent start` as a named agent (`cloud-<provider>-<id>`), so they also appear under Running agents and can receive prompts and scheduled prompts. Opening the same Kiro or Claude session again reuses that live agent and does not create another tab. If start fails, the tab created for that attempt is closed.

| Provider | Command in the tab |
| --- | --- |
| Kiro | `kiro-cli chat --resume-id <id> --trust-workspace` (the flag answers Kiro's "Trust this workspace?" for that launch only; left out when `agents.trust_folders` is false) |
| Claude Code | `claude --cloud <claude.ai/code URL or id>`; Claude's folder-trust screen is answered from `agents.json` `startup_forms` |
| Codex and Antigravity | With a session ID the tab runs `aao agents console provider:id`. Type a prompt to send, `/log` to reload or `/quit` to close. Without an ID the legacy Codex command requires a CLI build supporting `codex cloud`. |

Rules:

- Treat a cloud task as a unit of work on the GitHub Project: put the task URL in the issue's claim comment and set **Agent** to the provider (e.g. Codex) while it runs.
- A cloud agent works from the pushed branch, not your working tree: push first.
- Cloud agents count against the same subscription windows as the local CLI; check the Quotas tab before fanning out.
- Add a provider by writing a collector returning `_task(...)` rows and registering it in `CLOUD_PROVIDERS`.
