# Simulation service

Accounts enabled by the administrator chat with an agent that runs simulations on the administrator's Mac mini, in the
simulation folder (Google Drive `mumax_Sim_KM`): a new simulation, or the continuation of a run kept there.

## Parts

| Part | Where | What it does |
|---|---|---|
| Simulation tab | `index.html` (`sim*` functions), tests `tests/simulation.spec.js` | Sends messages (`sim_send`), polls (`sim_get`), shows replies, figures and GPU requests. Admin tab: approvals. |
| Backend | Apps Script, section "Simulation service" (`sim_` actions, `docs/API.md`) | Conversations as JSON files in the Drive folder `_sim`; queue; figures; approvals. |
| Worker | `sim_worker/worker.py` on the Mac mini (launchd), tests `sim_worker/test_worker.py` | Claims a waiting conversation, runs one turn of Claude Code there, reports the reply. |
| Agent | Claude Code, headless, `--bare`, instructions `sim_worker/AGENT_GUIDE.md` | Reads the library, writes scripts, runs CPU models, prepares GPU jobs. |
| Cost rules | `sim_worker/gpu.py`, ledger `~/.wako_sim/ledger.json` | See below. |

## Rules of the owner

- CPU work runs on the Mac mini.
- GPU (Gongji, one RTX 5090, 3.25 CNY per hour): every job gets a budget of 1.2 x its estimate, and the platform timeout
  is set from the budget, so a job cannot cost more than its budget.
- A conversation may commit up to 30 CNY of budget without approval. A request beyond that (or beyond the monthly cap
  of the service, 300 CNY) waits until an administrator approves it in the Admin tab.

## Isolation

The agent runs for other people, so it is confined:
- one tool, Bash, inside the macOS sandbox of Claude Code (`sandbox.enabled`, no unsandboxed commands);
- reads: the simulation library only (the rest of the home folder is denied); writes: the folder of its conversation
  (`mumax_Sim_KM/_service/threads/<account>/<conversation>/`) and the temporary directory; no network;
- no key in its environment: the Anthropic key comes from a key helper, the GPU keys are read only by the worker;
- `--bare`: no hooks, no project settings, no CLAUDE.md discovery, no MCP servers from the folder.

Checked on the Mac mini on 2026-12-03 with a script run by the agent inside the sandbox (Claude Code 2.1.330): reads of
`~/.zshrc`, `~/.wako_sim/*`, `~/.suanli`, `~/.ssh`, `~/Documents` and the other Google Drive folders denied; writes to the
library, to another conversation folder, to `~/wako_sim` and to `~/Library/LaunchAgents` denied; network denied; no key
in the environment; allowed: reading the library, writing its own folder and the temporary directory.

## Setup on the Mac mini

1. `git clone https://github.com/Wako205/Wako ~/wako_sim/repo` (update: `git -C ~/wako_sim/repo pull`).
2. `bash ~/wako_sim/repo/sim_worker/install.sh`: creates `~/.wako_sim/` (config, a new worker secret, the key helper)
   and the launchd job file `~/.wako_sim/com.wako.sim-worker.plist` (not installed, so nothing starts by itself).
3. The Anthropic API key of the service: `~/.wako_sim/anthropic_key` (one line, mode 600), else `ANTHROPIC_API_KEY` of `~/.zshrc`.
4. The administrator copies the worker secret into the Script Property `SIM_WORKER_SECRET` and lists the accounts in
   `SIM_USERS` (comma separated, `*` for all; administrators always have access).
5. Start (and at every login from then on): `cp ~/.wako_sim/com.wako.sim-worker.plist ~/Library/LaunchAgents/ && launchctl load ~/Library/LaunchAgents/com.wako.sim-worker.plist`. Log: `~/.wako_sim/worker.log`.

## Status

- Stage 1 (done in code): chat, CPU simulations, GPU requests with the 30 CNY rule and approvals. GPU requests are
  accepted in test mode (`dry_run`): nothing is submitted, nothing is spent.
- Stage 2 (open): submission to Gongji with the budget timeout, monitoring, pull of the results from the NAS, and the
  follow-up turn of the agent when a job ends. Needs one paid smoke test approved by the owner (`gpu.live`).
- Open: long CPU runs beyond one turn (25 min); a per-account switch in the Admin tab instead of `SIM_USERS`.
