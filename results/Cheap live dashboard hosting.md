# Host the dashboard cheaply and privately

**Use an AWS Lightsail 2 GB Linux instance at $12 per month as the practical default.** It is not the lowest advertised VM price, but this repository already has Lightsail deployment support, the plan includes a public IPv4 address, 60 GB SSD storage and 3 TB transfer, and a normal Linux filesystem preserves the dashboard's CSV and JSONL history. ([AWS Lightsail bundles](https://docs.aws.amazon.com/lightsail/latest/userguide/amazon-lightsail-bundles.html)) Hetzner can reduce the monthly server bill to roughly $6.49 before IPv4 and tax, but migration work and separately billed addressing narrow the real saving. ([Hetzner 2026 pricing](https://docs.hetzner.com/general/infrastructure-and-availability/price-adjustment/); [Hetzner billing](https://docs.hetzner.com/cloud/billing/faq/)) If spending nothing matters more than continuous uptime, keep the process on an existing computer and use free Tailscale Serve; that is private remote access, not dependable hosting. ([Tailscale pricing](https://tailscale.com/pricing); [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve)) Whichever route you choose, **do not publish the current dashboard directly to the Internet** because it exposes Kalshi balances, positions and trading information.

## Lightsail minimizes total cost for this repository

The relevant price is not the smallest VM on a provider's page. The dashboard keeps a Python process running continuously, polls external APIs, writes persistent history and performs repeated simulations across stations. This repository also records memory trouble on its 2 GB host when code reads an entire daily CSV, so 512 MB and 1 GB plans are risky even when their sticker price looks attractive. The code should continue streaming or tailing history, and the service should have a memory limit and restart policy. A **2 GB plan is the floor, not a promise of excess capacity**.

Lightsail packages the pieces this application needs into one predictable bill. Its 2 GB Linux bundle with public IPv4 is **$12 per month**, including 60 GB SSD and 3 TB transfer. ([AWS Lightsail bundles](https://docs.aws.amazon.com/lightsail/latest/userguide/amazon-lightsail-bundles.html); [AWS Lightsail pricing](https://aws.amazon.com/lightsail/pricing/)) More importantly, the repository already contains `scripts/deploy_lightsail.sh`, so this choice avoids adapting the process model, storage paths and deployment flow to a new platform. If a Lightsail instance is already running for this project, exposing it securely can have **zero incremental compute cost**.

Hetzner is the strongest cash-price alternative. Its European CX23 price is **$6.49 per month before tax and a separately billed primary IPv4 address**, and Hetzner supplies a stateful firewall and advertises a 99.9% uptime SLA. ([Hetzner price adjustment](https://docs.hetzner.com/general/infrastructure-and-availability/price-adjustment/); [Hetzner Cloud](https://www.hetzner.com/cloud/)) Moving there makes sense if saving roughly several dollars every month justifies rebuilding and testing deployment. DigitalOcean's equivalent cited 2 GB tier is also $12 per month, so it offers little price advantage over Lightsail for this codebase. ([DigitalOcean Droplet pricing](https://www.digitalocean.com/pricing/droplets))

## Free access and dependable hosting solve different problems

The cheapest possible arrangement is **$0 Tailscale Serve on a computer you already own**. Tailscale's Personal plan is free for non-commercial use for up to six users, and Serve provides an HTTPS URL reachable only by authenticated members of the private tailnet. ([Tailscale pricing](https://tailscale.com/pricing); [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve)) This is the safest choice when only you need the dashboard and your computer is already running. It does not require router port forwarding or a public IP.

The tradeoff is availability. The dashboard and collector stop when the computer sleeps, reboots, loses power or Internet access, or fails to restart its Flask and Tailscale services. Tailscale supplies reachability, while the local computer still supplies all computation and storage. For occasional viewing this is reasonable; for continuous collection or decision-time access, a VPS is worth the monthly fee.

Cloudflare Tunnel is the better home-hosted choice when you need a conventional browser link on devices without Tailscale. The connector uses outbound-only connections, so no inbound router port needs to be opened. ([Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/)) Put Cloudflare Access in front of it with a deny-by-default policy restricted to your identity; Cloudflare warns that creating the public route before Access protection exposes the application. A stable hostname also requires a domain in the Cloudflare account. ([Cloudflare self-hosted applications](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/))

## Managed platforms lose their advantage at two gigabytes

Managed application platforms look inexpensive at their smallest sizes, but this workload needs continuous execution and durable files. Fly.io lists an always-running shared CPU Machine at about **$4.39 per month for 512 MB and $8.78 for 1 GB**, with volumes at $0.15 per GB-month; keeping a collector alive also requires configuring at least one Machine not to stop when HTTP traffic is quiet. ([Fly.io pricing update](https://fly.io/pricing-update/); [Fly.io web app guide](https://fly.io/web-app-with-postgres/)) Those sizes remain below this repository's safer memory target.

Railway Hobby has a **$5 monthly minimum that includes $5 of resource usage**, but it charges $10 per GB-month of RAM plus CPU, storage and egress. A continuously resident process near 2 GB therefore will not remain a $5 service. ([Railway pricing](https://docs.railway.com/pricing/plans)) Render Free is unsuitable because it sleeps after 15 minutes without inbound traffic and loses local filesystem changes on restart or redeploy. Paid Render starts at $6 for only 256 MB, while its 1 GB tier is $19 before persistent disk. ([Render free services](https://render.com/docs/free); [Render pricing](https://render.com/pricing)) PythonAnywhere's $10 Developer plan includes 5 GB storage and an always-on task allowance, but the current combined Flask-and-background-thread process would likely need to be split into a WSGI web app and a separate collector task. ([PythonAnywhere pricing](https://www.pythonanywhere.com/pricing/))

| Option | Realistic starting cost | Persistent local data | Main drawback |
| --- | ---: | --- | --- |
| **AWS Lightsail 2 GB** | **$12/month** | Included SSD | Must administer Linux; 2 GB still needs careful streaming |
| Hetzner CX23 | $6.49/month plus IPv4 and tax | Included disk | Migration and final IP cost; location and account setup |
| DigitalOcean 2 GB | $12/month | Included SSD | No material saving over existing Lightsail workflow |
| Fly.io | $8.78/month at only 1 GB, plus volume | Paid volume | Still below the safer memory target |
| Railway Hobby | $5 minimum, usage can exceed it | $0.15/GB-month volume | 2 GB continuous RAM makes the true bill much higher |
| Render | $19/month at 1 GB, plus disk | Paid plans only | Poor value at the required memory level |
| Existing computer plus Tailscale | **$0** | Existing disk | Not continuously reliable; private devices only |
| Oracle Always Free | $0 when capacity is available | Free block volume | Capacity, account and support risk; no SLA |

Oracle Always Free is technically capable of supplying ARM capacity and persistent block storage at no charge, but Oracle states that capacity can be unavailable in the account's home region and Always Free services do not receive normal SLA or support protections. ([Oracle Always Free resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm); [Oracle Free Tier FAQ](https://www.oracle.com/cloud/free/faq/)) It is suitable for experimentation, not as the only collector or only copy of trading history.

## Authentication matters more than the public URL

The Flask service should bind to `127.0.0.1`, with Caddy or Nginx terminating HTTPS and proxying requests. Access should then be restricted through Tailscale, Cloudflare Access, or at minimum HTTPS-protected authentication. A public IP and TLS certificate do **not** authenticate a viewer. Direct exposure of port 8099 and direct router port forwarding should both be avoided.

The Kalshi RSA private key and other credentials belong in a provider secret store or a root-readable environment file, never in Git, a container image, browser JavaScript or logs. SSH should accept keys only, the firewall should expose only HTTPS and tightly restricted administration, and the service should run as an unprivileged user under `systemd` with automatic restart. Daily encrypted off-server backups should include `data/`, not just the source code, because those CSV and JSONL files are the irreplaceable decision history.

## Conclusion

The lowest bill and the best value are different answers. Tailscale on an existing computer wins on cash cost, while **Lightsail 2 GB wins on deployment risk and dependable operation for this repository**. Hetzner is worth considering only as a deliberate migration after measuring peak memory and confirming its final IPv4-inclusive price.

The next useful step is not buying a larger platform subscription. It is securing one small instance, measuring its actual memory for several full trading days, and moving up only if the measured peak approaches the limit. That keeps hosting cost tied to evidence rather than advertised minimums.
