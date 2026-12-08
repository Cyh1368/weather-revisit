# Research code

The [daily-high strategy validation](../results/Daily%20high%20strategy%20validation.md) covers the candidate and fill ledgers, later-period weather and price backtests, and commands for running the paper strategies.

`hourly-nyc/` is a self-contained, dry-run experiment for Kalshi's hourly NYC
temperature market. It is separate from the daily-high system and is not
deployed. Its README describes the data sources, model, commands, and open
validation work.

The daily-high research scripts here write outputs to `results/`. Historical
standalone backtests and their run instructions are in `archive/`. See
`docs/REPOSITORY_GUIDE.md` for the repository layout.
