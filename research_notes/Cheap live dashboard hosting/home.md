# Home hosting and secure tunnels

## What can be free for personal use and what must remain running locally?

### Takeaway
The lowest cash-cost option is to keep the dashboard on an existing computer and use free Tailscale Serve for private access. Cloudflare Tunnel plus Access can also be free, but a stable public hostname requires a domain, and both approaches still require the computer, Flask process, and tunnel client to remain running and connected.

### Cited Findings
- Tailscale's Personal plan is free for non-commercial home use and currently allows six users. — [Tailscale pricing](https://tailscale.com/pricing)
- Tailscale Serve proxies a local port to an HTTPS URL available only inside the user's tailnet; normal tailnet access-control rules still apply. — [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve)
- Tailscale describes a tailnet as private and inaccessible from the public Internet; devices receive private Tailscale addresses. — [What is a tailnet?](https://tailscale.com/docs/concepts/tailnet)
- Cloudflare advertises a Zero Trust Free plan, although onboarding still asks for payment details and says the free plan will not be charged. — [Cloudflare Zero Trust setup](https://developers.cloudflare.com/cloudflare-one/setup/)
- Cloudflare Tunnel requires `cloudflared` on the origin. It establishes outbound-only connections, so the origin does not need a publicly routable IP or inbound firewall opening. — [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/)
- Publishing a Cloudflare Access self-hosted application under a public hostname requires an active domain in the user's Cloudflare account. — [Cloudflare self-hosted application](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/)
- ngrok's Free plan is $0 but includes only one-time $5 usage, no usage beyond that credit, up to three endpoints, 1 GB transfer, 20,000 HTTP/S requests, an interstitial page, and an assigned development domain. The Hobbyist plan is $10 monthly with $10 included usage. — [ngrok pricing](https://ngrok.com/pricing)
- ngrok says its agent automatically reconnects after a Wi-Fi or IP-address change. — [ngrok FAQ](https://ngrok.com/faq)

### Inferences
- Tailscale Serve is the strongest $0 choice for one person accessing the dashboard from their own phone/laptop, because it does not publish the dashboard to unauthenticated Internet users.
- Cloudflare Tunnel plus Access is the strongest low-cost choice when the user wants a normal browser link that works without installing Tailscale on every client. The cash cost can be only the domain registration, but the home computer remains the origin.
- Dynamic residential IP changes are handled by these outbound agents, so router port forwarding and dynamic DNS are unnecessary.

### Gaps
- Cloudflare's public plan page did not expose a durable, machine-readable statement of all current Free-plan quotas; the notes therefore do not state a user-count limit.
- Domain registration cost varies by top-level domain and registrar and is outside the tunnel service price.

## Which approach is safest for private Kalshi portfolio and balance data?

### Takeaway
For access only by the owner, Tailscale Serve is safest and simplest because the URL is private to authenticated tailnet members. If a public browser-reachable hostname is necessary, use Cloudflare Tunnel with a deny-by-default Access application restricted to the owner's email or identity provider; do not expose Flask directly and do not use an unprotected Funnel URL.

### Cited Findings
- Tailscale Serve is only accessible to tailnet members, supports HTTPS, and applies tailnet access-control rules. — [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve); [sharing a local server](https://tailscale.com/docs/use-cases/application-testing/share-local-dev-server-with-team)
- Tailscale can share a specific machine with an external authenticated user without exposing it to the public Internet, and the shared machine is visible only to that recipient rather than their entire tailnet. — [Tailscale machine sharing](https://tailscale.com/docs/features/sharing)
- Cloudflare Access sits in front of self-hosted applications and checks requests against policy. Self-hosted public applications are deny-by-default, and Cloudflare recommends creating Access protection before the tunnel route because otherwise the application is public to anyone. — [Cloudflare application types](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/choose-application-type/); [Cloudflare self-hosted application](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/)
- Cloudflare can authenticate an approved email address using a single-use email PIN that expires after ten minutes. — [Cloudflare one-time PIN](https://developers.cloudflare.com/cloudflare-one/integrations/identity-providers/one-time-pin/)
- Cloudflare Tunnel can block all inbound origin traffic and route requests over outbound-only connections. — [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/)
- Tailscale Funnel is Internet-public, even though it hides the device's IP and uses an encrypted relay. Its documentation says Funnel is completely public, TLS-only, limited to specified ports, and subject to non-configurable bandwidth limits. — [Tailscale Funnel](https://tailscale.com/docs/features/tailscale-funnel)
- ngrok supports edge OAuth, OIDC, SAML, JWT, mutual TLS, and IP/CIDR restrictions, but says configuration security is the user's responsibility. Its Free plan lists three monthly active users for traffic identity. — [ngrok security](https://ngrok.com/security); [ngrok pricing](https://ngrok.com/pricing)

### Inferences
- Recommended order for this private financial dashboard: (1) Tailscale Serve, (2) Cloudflare Tunnel plus Access, (3) ngrok with explicit edge authentication. Tailscale Funnel is suitable only if the application itself gains strong authentication, and provides no cost or security advantage here over private Serve.
- The Flask server should bind to `127.0.0.1`, with only the tunnel/Serve agent proxying it. The Kalshi private key and `.env` must never be served as static files or committed to source control.
- Direct router port forwarding should not be used. It exposes the origin, adds TLS and authentication work, and removes the identity-aware gate supplied by Tailscale or Cloudflare.

### Gaps
- The dashboard's own authentication behavior was not reviewed in this subtask. The recommendation assumes it currently lacks strong application-level authentication.

## What reliability and power or Internet drawbacks make home hosting unsuitable for an always-on trading dashboard?

### Takeaway
Every home-tunnel option provides reachability, not hosting. The dashboard disappears when the local computer sleeps, reboots without restarting services, loses power, loses Internet, or the Flask/tunnel process stops. This is acceptable for occasional personal viewing but weaker than a VPS for continuous collection, automated trading, and decision-time availability.

### Cited Findings
- Tailscale Serve proxies to a service running on the local device, and its foreground example ends when the user presses Ctrl-C unless separately configured as a persistent background service. — [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve)
- Cloudflare Tunnel depends on one or more `cloudflared` connector processes running at the origin; multiple connectors can be used for resilience, which implies a single home connector is a single point of failure. — [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/)
- Tailscale Funnel sends traffic through a relay to the user's device, so the device remains the serving endpoint despite its public URL. — [Tailscale Funnel](https://tailscale.com/docs/features/tailscale-funnel)
- ngrok describes the agent as the component that reconnects after network changes; service therefore still depends on that local agent and local application. — [ngrok FAQ](https://ngrok.com/faq)

### Inferences
- A laptop is a poor always-on origin because normal sleep, travel, closing the lid, OS updates, and Wi-Fi changes interrupt both collection and access. A dedicated low-power mini-PC with sleep disabled and automatic service restart is better, but adds electricity and maintenance.
- A UPS can mitigate short power interruptions but not ISP outages. Redundant connectors help only if they run on independent available machines and networks.
- Because this dashboard records local CSV/JSONL history and may execute time-sensitive logic, downtime can create missing observations rather than merely a temporarily unavailable page. For continuous operation, a small VPS is worth a few dollars per month even if a tunnel is nominally free.

### Gaps
- Home electricity prices, ISP reliability, upload bandwidth, and outage frequency depend on the user's location and service and were not supplied.
