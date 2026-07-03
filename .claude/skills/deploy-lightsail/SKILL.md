---
name: deploy-lightsail
description: Deploy committed changes to the live Lightsail trading box (ubuntu@52.208.3.202) and restart the pm2 processes with a health check. Use this whenever the user says deploy, ship, push to lightsail, "update the lightsail process", restart the live dashboard/collector, or make a change take effect in live trading — and after ANY edit to live_dashboard.py, collector.py, forecast.py, asos_temp.py, fetch_*.py, dashboard.py, or kalshi_auth.py that should go live. A change that is only committed locally does NOT affect trading until this runs.
---

# Deploy to Lightsail

The whole procedure is one script. Do not deploy any other way (never scp/rsync
source files to the box — that is how the remote tree got dirty in the past).

## Steps

1. Make sure the work is committed locally (`git status` — tracked files clean).
   The script deploys HEAD of `main` and refuses a dirty tree.

2. Run:

   ```bash
   bash scripts/deploy_lightsail.sh
   ```

   Add `--collector` **only if** `collector.py`, `forecast.py`, `fetch_metar.py`,
   or `kalshi_auth.py` changed (the collector imports those). Dashboard-only
   changes must not restart the collector — it is writing per-tick CSVs.

3. Expect the script to print, in order: local-clean check, `check.sh` OK, push,
   remote-clean check, `git pull --ff-only`, restart, then:

   ```
     weather-dashboard: online
     dashboard :8099 -> HTTP 200
   DEPLOY OK — <sha> live on Lightsail
   ```

   Anything else is a failure — read the script's error message; each one names
   the exact follow-up command.

## Failure modes

- **"Remote tree is dirty"** — someone edited files on the box directly. Inspect
  with the printed ssh command. If the remote diff is a stale copy of work that
  is already committed locally (compare against `git log -p -1`), rerun with
  `--force-clean` (it saves the discarded diff to `/tmp/discarded.diff` on the
  box first). If the remote diff contains logic that does NOT exist locally,
  STOP and surface it to the user — force-cleaning would destroy live-only work.
- **`git pull --ff-only` fails** — remote has commits local doesn't. Run
  `git fetch origin && git log HEAD..origin/main --oneline` locally, reconcile,
  then redeploy.
- **":8099 not up yet" retries** — normal for the first minutes after a restart:
  live_dashboard runs its MADIS/ensemble startup seed before binding the port,
  and the script polls for up to ~6 min. Only a final non-200 is a failure.
- **Process not online / HTTP != 200 after the polling window** — inspect:
  `ssh -i /home/chengyou1368/polymarket-bot/keys/LightsailDefaultKey-eu-west-1.pem ubuntu@52.208.3.202 "pm2 logs weather-dashboard --lines 50 --nostream"`.
  A Python traceback at startup means the deployed commit is broken on
  Python 3.12 (the box) even if it ran locally on 3.14 — fix locally, redeploy.
  To roll back fast: on the box `git reset --hard <last-good-sha> && pm2 restart weather-dashboard`.
- **SSH timeout** — the 2 GB box may be OOM-thrashing. Wait ~2 min and retry;
  see the memory note in CLAUDE.md (never add code that reads whole daily CSVs).

## Safety facts

- The Lightsail box is the **ARMED** auto-trading host (marker file
  `data/AUTO_EXIT_ARMED` on the box). Restarting `weather-dashboard` is safe —
  arming persists via that marker. Never create that marker on any other host,
  and never delete it on the box as part of a deploy.
- `pm2 restart` alone (without the git steps) is the right move when the goal is
  only to bounce a wedged process, not to ship code:
  `ssh -i <key> ubuntu@52.208.3.202 "pm2 restart weather-dashboard"`.
