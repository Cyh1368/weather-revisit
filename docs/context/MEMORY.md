# Repo memory

> Agents: when you learn durable facts about this repo (a fix for a recurring
> problem, a preference stated by the maintainer, a constraint discovered the
> hard way), append a date-stamped entry under 3 sentences. Never rewrite prior
> entries.

- 2026-07-07 — Maintainer prefers rare big wins over scalps (low-freq lotto-tail
  direction); don't propose high-frequency scalping strategies.
- 2026-07-07 — `scripts/check.sh` is the single verification entry point; tests
  are plain python (`python3 test_asos_temp.py`), no pytest installed.
- 2026-07-07 — The ASOS rolling-5-min pipeline exists and is tested but the live
  `collector.py` on Lightsail does not use it yet.
