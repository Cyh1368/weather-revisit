# Managed application platforms

## Which low-cost plans can keep an always-running Flask collector/dashboard alive?

### Takeaway
Fly.io is the lowest clearly documented managed option for a continuously running small process, roughly $2.19/month for 256 MB after its October 2026 price change, but 512 MB or 1 GB is more realistic and costs about $4.39 or $8.78/month before storage. Railway Hobby has a $5 minimum that includes $5 of usage and is simpler to budget initially. Render Free and Railway Free are unsuitable for a reliable collector, while PythonAnywhere starts at $10/month.

### Cited Findings
- Fly.io's October 1, 2026 pricing lists an always-running `shared-cpu-1x` Machine at $2.19/month with 256 MB, $4.39/month with 512 MB, and $8.78/month with 1 GB; compute is billed by the second while running. — [Fly.io 2026 pricing update](https://fly.io/pricing-update/)
- Fly can stop quiet Machines and restart them on traffic, but `min_machines_running = 1` keeps one Machine warm; this matters because a background collector cannot be allowed to stop merely because no browser is visiting. — [Fly.io web app guide](https://fly.io/web-app-with-postgres/)
- Railway Hobby is $5/month and includes $5/month of resource usage; overages are the difference above the included $5. Railway bills RAM at $10/GB-month, CPU at $20/vCPU-month, egress at $0.05/GB, and volume storage at $0.15/GB-month. — [Railway pricing plans](https://docs.railway.com/pricing/plans)
- Railway Free includes only $1 of monthly credit. The official page describes it for small apps, not an assured always-running collector, and only Enterprise carries an uptime SLA. — [Railway pricing plans](https://docs.railway.com/pricing/plans)
- Render's free web services sleep after 15 minutes without inbound traffic, take about a minute to restart, may be restarted at any time, and may be suspended for unusually high service-initiated internet traffic. These properties conflict with continuous polling. — [Render free service documentation](https://render.com/docs/free)
- Render paid compute starts at $6/month for only 256 MB RAM; the next listed tier is $19/month for 1 GB. Paid compute does not have the free tier's idle sleep behavior. — [Render pricing](https://render.com/pricing)
- PythonAnywhere's Developer plan is $10/month, includes one web app, unrestricted outbound internet, 5 GB disk, and 5,000 CPU-seconds/day for consoles, scheduled tasks, and always-on tasks. — [PythonAnywhere pricing](https://www.pythonanywhere.com/pricing/)

### Inferences
- The dashboard performs repeated Monte Carlo work across many stations, so 256 MB should be treated as an experiment rather than a safe recommendation. Fly 512 MB at about $4.39 plus a small volume, or Railway Hobby at $5 plus any usage above the included credit, are the realistic price floor among managed platforms.
- Railway is likely the easiest managed option for a user who wants Git-based deployment and predictable initial spend. Fly may be cheaper but requires more infrastructure configuration and careful `auto_stop_machines` settings.
- PythonAnywhere can host Flask and an always-on task, but a single process that both serves Flask and runs background threads may require adapting the current launch model to PythonAnywhere's WSGI plus task structure.

### Gaps
- Official pricing does not predict the dashboard's actual Railway CPU and RAM bill; it requires measuring live resource use.
- Fly's official pricing pages varied by region and showed both pre- and post-October tables in search results. The October 1, 2026 update is the controlling source for the requested date.

## Which support persistent local storage without losing CSV/JSONL history on redeploy?

### Takeaway
Fly and Railway both offer inexpensive persistent volumes at $0.15/GB-month. Render supports persistent disks only on paid compute and charges $0.25/GB-month. PythonAnywhere includes 5 GB disk in its $10 Developer plan.

### Cited Findings
- Fly Volumes are local persistent storage for Machines, cost $0.15/GB-month, and are billed even when the attached Machine is stopped. Daily volume snapshots are enabled by default with five-day retention; snapshots cost $0.08/GB-month with the first 10 GB free. — [Fly.io resource pricing](https://www.fly.io/docs/about/pricing/)
- Railway Hobby supports volumes up to 5 GB per service and prices volume storage at $0.15/GB-month. Hobby volume data is retained for 60 days after plan cancellation. — [Railway pricing plans](https://docs.railway.com/pricing/plans)
- Render filesystems are ephemeral by default. Free web services lose local changes on restart, redeploy, or idle spin-down and cannot attach a persistent disk. — [Render free service documentation](https://render.com/docs/free)
- Render paid services can attach persistent disks at $0.25/GB-month. A service with a persistent disk loses Render's zero-downtime deployment behavior and cannot scale to multiple instances. — [Render pricing](https://render.com/pricing); [Render deployment documentation](https://render.com/docs/deploys); [Render scaling documentation](https://render.com/docs/scaling)
- PythonAnywhere Developer includes 5 GB disk space. — [PythonAnywhere pricing](https://www.pythonanywhere.com/pricing/)

### Inferences
- The dashboard's append-only CSV and JSONL design maps naturally to a single attached volume. Fly's automatic snapshots are a useful advantage, but an off-platform backup is still appropriate because the volume is local to one Machine/region.
- Render's true minimum for this workload is at least $6 compute plus disk, not $0. Its 256 MB paid plan may also be too small, making the practical cost closer to $19 plus storage.
- Railway's $5 credit may cover a lightly used service plus a small volume only if average RAM and CPU remain low. A continuously resident 0.5 GB process can consume much of the credit from RAM alone.

### Gaps
- PythonAnywhere's pricing page confirms included disk but does not, on the cited page, spell out filesystem durability semantics across web app reloads. It is established account storage, but backup behavior was not documented in the reviewed official page.

## Which options become more expensive once persistence and uptime are included?

### Takeaway
Render Free is the clearest false economy because continuous execution and persistent files both require upgrading. Railway remains near $5 only for very light usage. Fly has the lowest transparent base cost but dedicated IPv4 and sufficient RAM can raise it. PythonAnywhere is a straightforward $10 alternative with bundled disk but needs architectural adaptation.

### Cited Findings
- Render's minimum paid compute is $6/month for 256 MB, persistent disks are $0.25/GB-month, and Hobby includes only 5 GB outbound bandwidth before $0.15/GB overage. — [Render pricing](https://render.com/pricing)
- Railway's $5 Hobby subscription is a minimum, not a cap; it includes $5 usage and bills usage above that amount. — [Railway pricing plans](https://docs.railway.com/pricing/plans)
- Fly's dedicated IPv4 address is $2/month, while every app receives shared IPv4 and Anycast IPv6; North America and Europe egress is $0.02/GB and volumes cost $0.15/GB-month. — [Fly pricing](https://fly.io/pricing/)
- Render web services receive a public `onrender.com` URL, managed TLS, and custom-domain support. — [Render web service documentation](https://render.com/docs/web-services)
- Render supports environment variables and secret files so credentials do not need to be committed to source control. Secret files appear under `/etc/secrets`; the documentation explicitly warns not to commit credentials. — [Render environment variables and secrets](https://render.com/docs/configure-environment-variables)

### Inferences
- No public deployment should expose this dashboard unchanged. It contains Kalshi balances, positions, and trading signals. The application needs authentication in front of every route, HTTPS, and preferably an IP allowlist or private overlay network.
- Kalshi's RSA private key should be supplied through the platform's secret manager or a root-readable secret file, never committed in `.env`, copied into a container image, or printed in logs.
- Managed public URLs and TLS do not provide user authentication. Basic Auth behind HTTPS is a minimum; an identity-aware proxy or private VPN is safer for financial data.
- For this project, a small VPS may be both cheaper and easier than adapting to PaaS filesystem and process constraints, especially because the repository already contains Lightsail deployment scripts.

### Gaps
- The cited managed platforms document secret storage and public URLs, but their entry-level plans generally do not include application-level login for arbitrary Flask apps; this must be implemented in the app or placed in a reverse proxy.
