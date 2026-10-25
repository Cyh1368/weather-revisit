# Research code

`hourly-nyc/` is a self-contained, dry-run experiment for Kalshi's hourly NYC
temperature market. It is separate from the daily-high system and is not
deployed. Its README describes the data sources, model, commands, and open
validation work.

The root-level backtest and analysis scripts remain beside the daily-high data
and modules they read. They are historical/research tools, not production entry
points; see `docs/REPOSITORY_GUIDE.md` for their context.
