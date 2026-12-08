# weather-revisit

This repo studies and trades Kalshi daily-high temperature contracts. The weekly
model starts with the 19:00 UTC market midpoint. A ridge logistic regression
adjusts it using the prior hour’s price move and a city-specific estimate of how
much warmer the day could get. It refits every seven days on 29 days of history
with settled labels.

The runner checks the live price and depth before submitting a fill-or-kill
order. It takes at most one contract per city-day, with a $1 modeled cost cap,
and holds through settlement. Paper mode is the default.

The weekly model earned $0.99 on 52 paper trades from October 1 to December 6,
2026. The frozen September model lost $0.63. The sample is too small to establish
a reliable edge.

- [Setup and credentials](#run-on-an-always-awake-computer)
- [Repository guide](docs/REPOSITORY_GUIDE.md)
- [Research report](results/Daily%20high%20strategy%20validation.md)

## Appendix

### Backtest results

Paper P&L includes rounded taker fees and a 1¢ execution allowance per
contract. The weekly rolling model spent $33.01 in the replay. Its $1.62
improvement over the frozen fit had a paired 95% interval of −$4.77 to +$8.10.

| Schedule | Trades | October net | Nov 1–Dec 6 net | Combined net |
|---|---:|---:|---:|---:|
| Frozen September | 84 | +$1.16 | −$1.79 | −$0.63 |
| Weekly, trailing 29 days | 52 | −$0.41 | +$1.40 | +$0.99 |
| Every 28 days, trailing 29 days | 69 | +$1.16 | −$1.68 | −$0.52 |
| Weekly, expanding | 57 | +$0.26 | +$0.99 | +$1.25 |

![October and later-period net P&L by schedule](results/weekly-period-pnl.svg)

![Total net P&L by schedule](results/weekly-total-pnl.svg)

### Run records

The process makes its daily decision between 19:00:20 and 19:05 UTC.
Captures under `data/weekly_weather/{paper,live}` contain the inputs,
weekly fit, signals, and order journal. Later captures refresh exchange
settlements. Retain these directories across restarts. The standalone
collector and trainer are under `research/`.

### Run on an always-awake computer

Use a Linux host or Mac with continuous power and internet access. Disable
system sleep while plugged in. The display can sleep. Keep the host clock
synchronized. The trading window uses UTC regardless of the host time zone.

```sh
git clone https://github.com/Cyh1368/weather-revisit.git
cd weather-revisit
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python research/trade_weekly_weather.py --loop
```

Use Python 3.11 or later. The command above runs in paper mode and takes
its first capture during the next 19:00 UTC decision window.

#### Kalshi credentials

In your Kalshi production account, create a trading API key and save its API
key ID and downloaded RSA private key. From the repository root, create a
private `.env` using the template, then edit it locally.

```sh
umask 077
test -e .env || cp .env.example .env
chmod 600 .env
${EDITOR:-vi} .env
```

Set `KALSHI_API_KEY` to the key ID. Put the full multiline PEM on
`KALSHI_PRIVATE_KEY`, with the opening line starting immediately after the
equals sign. Keep the original header, footer and line breaks.

```dotenv
KALSHI_API_KEY=your-production-api-key-id
KALSHI_PRIVATE_KEY=-----BEGIN RSA PRIVATE KEY-----
paste-the-original-key-body-here
-----END RSA PRIVATE KEY-----
```

The runner reads `.env` from the checkout root. Git ignores that file.
To confirm the credentials without submitting an order, run a read-only
balance request and print only a success message.

```sh
PYTHONPATH=scripts .venv/bin/python -c 'from kalshi_auth import Kalshi; Kalshi().balance(); print("Kalshi authentication OK")'
```

#### Linux service with automatic restart

Create `~/.config/systemd/user/weather-weekly.service` with the following
contents. These paths assume the repository is in your home directory.
Adjust both paths if you cloned it elsewhere.

```ini
[Unit]
Description=Kalshi weekly daily-high strategy

[Service]
WorkingDirectory=%h/weather-revisit
ExecStart=%h/weather-revisit/.venv/bin/python -u research/trade_weekly_weather.py --loop
Restart=on-failure
RestartSec=15
UMask=0077

[Install]
WantedBy=default.target
```

```sh
sudo loginctl enable-linger "$(id -un)"
systemctl --user daemon-reload
systemctl --user enable --now weather-weekly.service
journalctl --user -u weather-weekly.service -f
```

After verifying a paper capture, append `--live` to the service's `ExecStart`
line to enable real orders. Run `systemctl --user daemon-reload` and
`systemctl --user restart weather-weekly.service` after editing. Stop it with
`systemctl --user stop weather-weekly.service`. Keep
`data/weekly_weather/live` across restarts so the runner retains its order
claims. Check that the dashboard's independent auto-entry process is stopped
before enabling live mode on the same account.

On macOS, a foreground run with
`caffeinate -i .venv/bin/python -u research/trade_weekly_weather.py --loop`
keeps the computer awake while the command runs. Keep that terminal session
open. Use the Linux service setup above for unattended restart after a reboot.
