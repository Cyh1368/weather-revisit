# Low cost VPS options

## What are the lowest current prices and included resources?

### Takeaway
The nominal cheapest paid VM is about $4 to $7 per month, but this repository already documents memory trouble on a 2 GB machine, so the meaningful comparison is at 2 GB or more. At that size, Hetzner's European CX23 is the lowest cited paid option at $6.49 per month before IPv4 and tax; AWS Lightsail and DigitalOcean are both $12 per month.

### Cited Findings
- AWS Lightsail Linux with public IPv4 currently lists 0.5 GB/20 GB/1 TB at $5, 1 GB/40 GB/2 TB at $7, and 2 GB/60 GB/3 TB at $12 per month. IPv6-only lowers those prices to $3.50, $5, and $10. — [AWS Lightsail bundles](https://docs.aws.amazon.com/lightsail/latest/userguide/amazon-lightsail-bundles.html)
- Lightsail bundle pricing includes public addressing and bundled SSD storage and transfer; transfer allowance is lower in several Asia-Pacific and South America regions. — [AWS Lightsail pricing](https://aws.amazon.com/lightsail/pricing/)
- DigitalOcean Basic Droplets list 512 MiB/10 GiB/500 GiB transfer at $4, 1 GiB/25 GiB/1,000 GiB at $6, and 2 GiB/50 GiB/2,000 GiB at $12 per month. Bundled plans include public IPv4 and are monthly capped. — [DigitalOcean Droplet pricing](https://www.digitalocean.com/pricing/droplets)
- DigitalOcean includes a free cloud firewall, monitoring, DNS, and 500 GiB or more of outbound transfer with each Droplet. — [DigitalOcean Droplets](https://www.digitalocean.com/products/droplets)
- Hetzner's June 15, 2026 price table lists the European CX23 at $6.49/month excluding IPv4, with CX33 at $9.99/month; the ARM CAX11 is $6.99/month. Hetzner bills primary IPs separately. — [Hetzner 2026 price adjustment](https://docs.hetzner.com/general/infrastructure-and-availability/price-adjustment/); [Hetzner billing FAQ](https://docs.hetzner.com/cloud/billing/faq/)
- Hetzner offers cloud locations in Germany, Finland, Singapore, Ashburn, and Hillsboro, plus a free stateful firewall. Its official site characterizes shared plans as suitable for personal sites, small databases, and low-to-moderate traffic. — [Hetzner Cloud](https://www.hetzner.com/cloud/)
- Vultr officially advertises shared Cloud Compute starting at $0.005/hour for 1 vCPU, 0.5 GB RAM, and 10 GB storage. Its current public pricing page blocked automated retrieval, so a reliable official 2 GB monthly figure was not available in this research. — [Vultr Cloud Compute](https://docs.vultr.com/product-overviews/cloud-compute)
- Oracle Always Free currently provides up to two AMD micro VMs, or ARM A1 capacity equivalent to 2 OCPUs and 12 GB RAM, in the account's home region. — [Oracle Always Free resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)
- Oracle Always Free Block Volume includes 200 GB total and five volume backups; a VM boot volume defaults to 50 GB. — [Oracle Always Free storage](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)

### Inferences
- A 512 MB or 1 GB plan is a false economy for this application because the repository records OOM problems on a 2 GB Lightsail host. The lowest sensible plan should therefore have at least 2 GB RAM, preferably 4 GB if full-day CSV processing remains.
- Hetzner CX23 is likely the lowest paid VPS with ample memory, but the final invoice requires adding a primary IPv4 charge and any applicable VAT.
- Lightsail's $12 2 GB plan is not the absolute cheapest, but it is the lowest-friction paid choice because the repository already contains a Lightsail deployment script and operating history.

### Gaps
- Hetzner's official pages retrieved here did not expose the current dollar amount for a primary IPv4 address, only that it is billed separately.
- Vultr's official pricing page returned HTTP 403, so only its official starting configuration and hourly price could be verified.

## Which options can run this dashboard continuously with persistent data and outbound APIs?

### Takeaway
All five VPS products are technically suitable because they provide a full Linux VM and local persistent disk. The main differentiators are adequate RAM, architecture compatibility, account reliability, and how much server administration the user accepts.

### Cited Findings
- DigitalOcean defines Droplets as Linux virtual machines with SSD storage and says they are suitable for Python and web applications; the customer manages the OS, application, and data. — [DigitalOcean Droplet pricing and FAQ](https://www.digitalocean.com/pricing/droplets)
- AWS Lightsail bundles provide Linux virtual servers, SSD storage, public addressing, and included transfer. — [AWS Lightsail bundles](https://docs.aws.amazon.com/lightsail/latest/userguide/amazon-lightsail-bundles.html)
- Hetzner provides Ubuntu, Debian, Fedora, API access, private networking, and free stateful firewalls on its cloud servers. — [Hetzner Cloud](https://www.hetzner.com/cloud/)
- Vultr describes Cloud Compute as a VM reached by SSH, with selectable OS, region, and plan. — [Vultr Cloud Compute](https://docs.vultr.com/product-overviews/cloud-compute)
- Oracle says Always Free VM and storage resources are available for the life of the account, but capacity can be unavailable in a home region and ARM/AMD instance selection is constrained by free-tier limits. — [Oracle Always Free resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)

### Inferences
- A normal Ubuntu VPS can run the existing Flask process under systemd and place Caddy or Nginx in front for HTTPS. The local CSV/JSONL files remain on the VM's boot disk across process restarts.
- Oracle's ARM free VM should run this mostly pure-Python project, but binary packages such as `cryptography` must be installed from ARM-compatible packages or wheels and tested before migration.
- A static public IPv4 is convenient but not mandatory if using a domain and IPv6-compatible access or a private overlay such as Tailscale. For direct `http://IP` access from arbitrary networks, IPv4 is the simplest.

### Gaps
- Provider documentation does not establish this repository's exact peak RAM requirement. The repository's own 2 GB OOM warning is stronger application-specific evidence than generic VM guidance.

## What hidden costs and reliability restrictions matter?

### Takeaway
Backups and public IPv4 can change the real monthly price. Oracle can be free but has capacity and account-state risks that make it less attractive for a trading dashboard whose availability and history matter.

### Cited Findings
- DigitalOcean weekly backups cost 20% and daily backups 30% of Droplet price; usage-based backups start at $0.01/GiB per month depending on frequency and retention. Snapshots cost $0.06/GB/month. — [DigitalOcean backup pricing](https://docs.digitalocean.com/products/backups/details/pricing/); [DigitalOcean Droplet pricing](https://www.digitalocean.com/pricing/droplets)
- Hetzner automated backups cost 20% of server price and provide seven backup slots. Primary IPs are separately billed, whether attached or not. — [Hetzner billing FAQ](https://docs.hetzner.com/cloud/billing/faq/)
- Oracle warns that Always Free capacity can be unavailable in a home region. Free accounts left idle for 30 days may be treated as abandoned and become eligible for suspension or termination. — [Oracle Always Free resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm); [Oracle Free Tier FAQ](https://www.oracle.com/cloud/free/faq/)
- Oracle requires the user to choose a home region carefully because Always Free compute can only be provisioned there; account creation generally requires a phone number and credit card. — [Oracle Free Tier documentation](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier.htm)
- Oracle states that Always Free services do not receive its Cloud Service Continuity Policy, SLA, or support policy protections. — [Oracle service descriptions](https://www.oracle.com/ae/a/ocom/docs/paas-iaas-universal-credits-3940775.pdf)
- Hetzner states a 99.9% uptime SLA and 24/7 email support for its cloud offering. — [Hetzner Cloud](https://www.hetzner.com/cloud/)

### Inferences
- Cheapest dependable recommendation: keep or create an AWS Lightsail 2 GB instance at $12/month if the existing deployment tooling is valuable. A move to Hetzner may save roughly several dollars monthly but creates migration work and requires validating US-region plan availability and final IPv4 pricing.
- Cheapest possible recommendation: Oracle Always Free ARM can be $0, but should not be the only copy of weather history or credentials. Automatic encrypted off-instance backups are essential.
- Backing up only code is insufficient. The changing `data/` CSV and JSONL history should be copied daily to object storage or another machine.
- Because the dashboard exposes balances, positions, and Kalshi tickers, publishing Flask directly on port 8099 is unsafe. Put it behind HTTPS plus authentication, or expose it only over a private VPN/overlay. Restrict SSH by key and firewall, and keep `.env` readable only by the service account.
- Do not run Flask's development server as the public edge. Use a production process manager/server and reverse proxy, with systemd restart behavior.

### Gaps
- Exact backup cost on Lightsail was not researched in this VPS-focused pass.
- The user's current Lightsail plan and whether an existing paid instance is already running were not confirmed; if it already exists, exposing it securely may have zero incremental compute cost.
