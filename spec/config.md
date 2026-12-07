# Configuration: `config.json`

Each person's settings live in `config.json` at the repository root: this computer, the SSH machines, every subscription and API account, how agents are started, which quotas are read, the web browser, dispatch workers and the end-to-end test matrix. It is **gitignored** and never committed. [example_config.json](../example_config.json) is the committed template; it shows every setting with made-up values.

- Loaded by `src/orchestrator/config.py` (schema `aao-config-v1`). `AAO_CONFIG=<path>` reads another file instead.
- `Settings` flattens it into the `AAO_*` names the code reads (`hosts.devbox.ssh` → `AAO_HOST_devbox_SSH`, `web.headed` → `AAO_WEB_HEADED`). An environment variable with that name overrides the value for one run, for example `AAO_E2E_CLIS=claude uv run pytest -m e2e`.
- **No secrets.** Passwords, tokens and API keys never go in `config.json`. An API-key account sets `secret_env` to the *name* of the environment variable holding its key. aao reads secrets from the process environment only. The optional Docker container gets them from `.env` ([.env.example](../.env.example)), which now holds only Docker variables and secrets.
- Missing `config.json`: aao uses defaults (only this computer, each CLI's default login) and prints how to create one.

## Commands

```sh
uv run aao config path       # where config.json is read from
uv run aao config init       # starter: this computer's name and CLIs, herdr's saved machines, no accounts
uv run aao config migrate    # convert an old .env (earlier versions) into config.json; reports keys it skipped
uv run aao config validate   # structure, unknown names, hosts, accounts, e2e modes
uv run aao accounts --agent claude   # accounts as configured, and which one is used next
```

`init` and `migrate` refuse to overwrite an existing file unless given `--force`.

## Reference

| Section | Field | Meaning | Default |
| --- | --- | --- | --- |
| `schema` | | always `"aao-config-v1"` | |
| `local` | `label` | name of this computer on the Machines tab | hostname |
| | `clis` | CLIs installed here (`agents.json` ids) | every `agents.json` CLI found on PATH |
| `hosts.<label>` | `ssh` | SSH target (an `~/.ssh/config` alias or `user@host`) | the label |
| | `herdr` | herdr machine label; omit when herdr does not run there | none: resources only, tagged "no herdr" |
| | `os` | `linux`, `macos`, `windows`, `freebsd` | `linux` |
| | `clis` | CLIs installed there, on the non-interactive SSH PATH | none |
| `accounts.<id>` | `agent` | `agents.json` id (claude, codex, cursor, copilot, opencode, kilo, hermes, zcode, ...) | required |
| | `plan` | plan name, free text (pro, max-5x, plus, team, free); matched against `data/plan_prices.json` | |
| | `tier` | `paid`, `free` or `api` | `paid` |
| | `home` | where this login lives (`CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `XDG_DATA_HOME`, or a Hermes profile name) | the CLI's default login |
| | `secret_env` | API-key accounts: name of the environment variable holding the key | |
| | `hosts` | `local` and/or host labels this login exists on | `["local"]` |
| | `priority` | lower is used first within a tier | 100 |
| | `monthly_usd` | what the plan costs, compared with API-equivalent cost | |
| `agents` | `permission_mode` | `auto` (each CLI's auto-approval mode) or `yolo` (skip every check; sandboxes only) | `auto` |
| | `trust_folders` | answer the "trust this folder?" screen from `agents.json` `startup_forms` | `true` |
| `quotas` | `screen_agents` | agents whose own quota is read: `/usage` screen (`quota_screen`) or quota command (`quota_command`, Grok); `[]` reads none | every agent with `quota_screen` or `quota_command` |
| | `web_targets` | web subscriptions whose usage page is read; `[]` reads none | `muse`, `flow`, `gemini` |
| | `copilot` | read Copilot quotas with the signed-in `gh` token | `true` |
| | `zai` | read Z.ai Coding Plan quotas with the local Z.ai API key (`ZAI_API_KEY` or `~/.zai/auth.json`) | `true` |
| `web` | `profile_dir` | saved browser logins, one per site; keep outside the repo | `~/.aao/browser-profiles` |
| | `browser` | `chrome` (installed Chrome; needed for Google sign-in) or empty for bundled Chromium | |
| | `headed` | visible browser window (fewer bot checks); web quota reads ignore it and stay headless | `true` |
| | `keep_open` | keep browsers open between commands | `true` |
| `dispatch` | `workers` | agents, paths and capabilities allowed to receive work ([dispatch rules](github_project.md)) | `[]` |
| `e2e` | `modes`, `clis`, `web`, `accounts`, `timeout`, `agent_cwd`, `models.<cli>` | end-to-end matrix ([testing.md](testing.md)) | |
| | `state_dir` (top level) | where collector snapshots go | `./state` |

Machines: the Machines tab shows `local`, every `hosts` entry and every machine saved in herdr, one card per SSH target ([machines.md](machines.md)). Accounts: [machines.md, Accounts](machines.md#accounts-several-logins-per-cli).

## First-run walkthrough (for the coding agent)

When `config.json` is missing (aao prints a notice, or `uv run aao config path` says *missing*), or the human asks to set up or change their configuration, walk them through it. Ask about **one section at a time** and keep the questions short. Show what you detected and ask them to confirm or correct it. Write nothing outside `config.json` without asking.

1. **Start the file.** If a `.env` from an earlier version exists, run `uv run aao config migrate`, show the human the result and the skipped keys, and ask what to change. Otherwise run `uv run aao config init`. Show the human the file.
2. **This computer.** Confirm `local.label` and the detected `local.clis`.
3. **Machines.** Show `herdr machine list --json` and the `Host` entries in `~/.ssh/config`. Ask which machines belong in the fleet. For each one:
   - Test key-based SSH: `ssh -o BatchMode=yes -o ConnectTimeout=10 <target> "uname -sm"`. If that fails, tell the human. Never type a password or passphrase for them.
   - Ask whether herdr should run there. If it should and the machine is not saved in herdr, explain that `herdr machine add <target>` installs herdr on the remote, and **ask before running it**. herdr has no build for some systems (FreeBSD); list such a machine without `herdr` and it is still probed for resources.
   - Ask which CLIs are installed there, and set `ssh`, `herdr`, `os` and `clis`.
4. **Accounts.** For each agent they use, ask for the plan and tier, and whether they have several logins for it. For each extra login, set `home` and tell them how to log it in once (for example `CLAUDE_CONFIG_DIR=~/.claude-work claude`, then `/login`). For an API-key account, ask for the **name** of the environment variable and set `secret_env`. Never ask for, display or write the key itself. Then ask for `hosts`, `priority` and optionally `monthly_usd`.
5. **Agents, quotas and web.** Explain `permission_mode` (`auto` is recommended; `yolo` only in sandboxes) and `trust_folders`. Confirm which quota sources to read and the web browser (`chrome`).
6. **Optional sections.** `dispatch.workers` only if they want aao to hand out work. `e2e` only if they will run `uv run pytest -m e2e`; warn that it spends tokens on every configured account.
7. **Check.** Run `uv run aao config validate` and `uv run aao accounts`, then `uv run aao collect machines`. Show the human which machines are online, which are tagged `herdr` or `no herdr`, and any problems. Fix the problems with them.

Rules for the walkthrough: confirm before every action outside this repository (installing herdr, adding herdr machines), never handle secrets, never commit `config.json`, and leave a value at its default when the human has no preference.
