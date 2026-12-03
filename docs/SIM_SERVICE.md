# Simulation platform

A tab of the site, only for the account Wako (`SIM_ACCOUNTS` in the backend), that works on the simulation projects of
Wako's Mac mini. A project is a top-level folder of the simulation library (Google Drive `mumax_Sim_KM`) with its
`session-notes.md` and `PROJECT_SUMMARY.html` (an older project may only have `PROJECT_SUMMARY_<x>.html`: its newest
one is used until the assistant writes `PROJECT_SUMMARY.html`); `ALL_PROJECTS_BRIEFING.html` at the root describes all
projects. The tab lists the projects with the progress read from their summaries; choosing one opens its single
conversation with the assistant, which works in that project folder. A new project gets a folder of its own at its
first reply. While the assistant works, the page shows its current step ("Working, 3 min, step 23: Test the run").

## Parts

| Part | Where | What it does |
|---|---|---|
| Simulation tab | `index.html` (`sim*` functions), tests `tests/simulation.spec.js` | Project cards (progress, summary, briefing), the conversation of a project, figures and pages of replies, GPU requests; green dot while the Mac mini is connected. Admin tab: approvals. |
| Backend | Apps Script, section "Simulation platform" (copy in `backend/sim.gs`; actions in `docs/API.md`) | Projects reported by the worker (`sim_library`), owners of new projects (`sim_owners`), one conversation per account and project (JSON files in the Drive folder `_sim`), queue, figures and pages, summaries read from Drive, approvals. |
| Worker | `sim_worker/worker.py` on the Mac mini (launchd), tests `sim_worker/test_worker.py` | Reports the projects, claims a waiting conversation, runs one turn of Claude Code for its project, reports the reply. |
| Agent | Claude Code, headless, `--bare`, instructions `sim_worker/AGENT_GUIDE.md` | Continues a project the way Wako's mumax+ workflow does: reads the notes and the summary first, works, records the turn in `session-notes.md` and updates `PROJECT_SUMMARY.html`. |
| Cost rules | `sim_worker/gpu.py`, ledger `~/.wako_sim/ledger.json` | See below. |

## Rules of the owner

- CPU work runs on the Mac mini.
- GPU (Gongji, one RTX 5090, 3.25 CNY per hour): every job gets a budget of 1.2 x its estimate, and the platform timeout
  is set from the budget, so a job cannot cost more than its budget.
- A conversation may commit up to 30 CNY of budget without approval. A request beyond that (or beyond the monthly cap
  of the service, 300 CNY) waits until Wako approves it in the Admin tab.

## Isolation

- One tool, Bash, inside the macOS sandbox of Claude Code (`sandbox.enabled`, no unsandboxed commands, no network).
- Reads: the simulation library only (the rest of the home folder is denied).
- Writes: the conversation folder (`mumax_Sim_KM/_service/threads/<account>/<conversation>/`, the working directory)
  and the temporary directory; the project folder when the account may write it (administrators, and the owner of a
  project created through the platform); for administrators also `session-notes.md` and `ALL_PROJECTS_BRIEFING.html`
  at the root. Settings files in any folder are never read (`--setting-sources user`).
- No key in the agent's environment: the Anthropic key comes from a key helper, the GPU keys are read only by the worker.

Checked on the Mac mini on 2026-12-03 with a script run by the agent inside the sandbox (Claude Code 2.1.330): reads of
`~/.zshrc`, `~/.wako_sim/*`, `~/.suanli`, `~/.ssh`, `~/Documents` and the other Google Drive folders denied; writes to the
library, to another conversation folder, to `~/wako_sim` and to `~/Library/LaunchAgents` denied; network denied; no key
in the environment; allowed: reading the library, writing its own folder and the temporary directory.

## Cloud-only files

Google Drive may keep a file of the library only in the cloud ("dataless"). A process started by launchd may not
download such a file: the read fails at once with `Resource deadlock avoided` (EDEADLK), and the processes it starts,
the agent included, inherit this (measured on the Mac mini, macOS 27.2, 2026-12-03). Hence:

- `mumax_Sim_KM` is kept offline (Finder: right-click, Make available offline; set on 2026-12-03).
- The worker switches downloads on for itself (`setiopolicy_np`, materialisation of dataless files); the agent inherits
  it, so its first read of such a file waits for the download.
- Before a turn the worker downloads the project's cloud-only files up to 200 MB (smallest first, at most 3 minutes),
  and every 10 minutes those of the whole library up to 1 GB.

## Setup on the Mac mini

1. `git clone https://github.com/Wako205/Wako ~/wako_sim/repo` (update: `git -C ~/wako_sim/repo pull`).
2. `bash ~/wako_sim/repo/sim_worker/install.sh`: creates `~/.wako_sim/` (config, a new worker secret, the key helper)
   and the launchd job file `~/.wako_sim/com.wako.sim-worker.plist` (not installed, so nothing starts by itself).
3. The Anthropic API key of the service: `~/.wako_sim/anthropic_key` (one line, mode 600), else `ANTHROPIC_API_KEY` of `~/.zshrc`.
4. The worker secret goes into the Script Property `SIM_WORKER_SECRET`.
5. Start (and at every login from then on): `cp ~/.wako_sim/com.wako.sim-worker.plist ~/Library/LaunchAgents/ && launchctl load ~/Library/LaunchAgents/com.wako.sim-worker.plist`. Restart after an update: `launchctl kickstart -k gui/$(id -u)/com.wako.sim-worker`. Log: `~/.wako_sim/worker.log`.

## Status

- Done: projects with progress, summaries and briefing; one conversation per project; new projects; CPU simulations;
  GPU requests with the 30 CNY rule and approvals. GPU requests are accepted in test mode (`dry_run`): nothing is
  submitted, nothing is spent.
- Open: submission to Gongji with the budget timeout, monitoring, pull of the results from the NAS, and the follow-up
  turn of the agent when a job ends (needs one paid smoke test approved by Wako, `gpu.live`); long CPU runs beyond one
  turn (25 min).
