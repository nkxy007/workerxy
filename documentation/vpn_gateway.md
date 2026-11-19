# WorkerXY VPN Gateway

The VPN Compose stack provides a reusable StrongSwan network namespace. WorkerXY
is its first consumer, but any container that needs access to protected remote
subnets can use the same `network_mode: service:vpn-gateway` pattern.

The initial configuration is an IKEv2 site-to-site tunnel using a pre-shared
key. It is split-tunnel: only traffic matching `VPN_REMOTE_SUBNET` is protected.

## How it works

The deployment in `docker-compose.vpn.yml` contains three composable services:

```text
                                      remote protected subnet
                                                │
                                      IKEv2/IPsec tunnel
                                                │ UDP 500/4500
┌───────────────────────────────────────────────▼─────────────┐
│ vpn-gateway network namespace                              │
│                                                           │
│  StrongSwan + strongMan UI         WorkerXY                │
│  charon/VICI + TCP 1515            shares this namespace   │
└───────────────────────────┬───────────────────────────────┘
                            │ Docker vpn-edge network
                      ┌─────▼──────┐
                      │ RabbitMQ   │
                      └────────────┘
```

`vpn-gateway` owns the Docker network interface and receives the minimum
`NET_ADMIN` capability required to install Linux IPsec/XFRM policies. WorkerXY
uses `network_mode: service:vpn-gateway`, so its traffic originates from the
same network namespace and automatically matches those policies. WorkerXY does
not receive `NET_ADMIN` itself.

At gateway startup, `entrypoint.sh`:

1. Validates the peer, identity, and subnet settings.
2. Reads the PSK from the Docker secret at `/run/secrets/vpn_psk`.
3. Renders an in-memory `/run/strongswan/swanctl.conf` with mode `0600`.
4. Starts StrongSwan `charon` and waits for its VICI control socket.
5. Loads credentials and the connection with `swanctl --load-all`.
6. Starts, traps, or only loads the tunnel according to `VPN_START_ACTION`.

The rendered configuration and PSK are not added to the image or repository.
Ports belonging to namespace-sharing consumers must be published by
`vpn-gateway`. Gateway-only startup publishes UDP 500/4500 and the management
port. Add `docker-compose.vpn.app-ports.yml` when deploying WorkerXY consumers
that require published ports 8000, 8001 and 8501. This lets an idle gateway run
alongside an existing host-based WorkerXY/Streamlit installation.

The gateway also runs the official strongMan v0.2.0 management application.
It connects directly to the local VICI Unix socket; VICI is not exposed over
the network. The browser interface is published separately on TCP 1515, bound
to the Docker host's loopback interface by default.

## WorkerXY running directly on the Docker host

In Admin Panel → VPN Setup, enable **Route this WorkerXY host to the remote VPN
subnets**, then save settings. Install the OS route helper once for the account
running Streamlit (replace `toffe` with that account on a new installation):

```bash
sudo ./scripts/install-vpn-host-routing.sh --user toffe
```

Packaging requirement: provisioning this helper for host-based WorkerXY is an
installation prerequisite to integrate into the product installer. Until that
installer is available, use the one-time command above. It is required before
applying host routes, not before starting Streamlit or saving VPN settings.
Streamlit can remain running during installation; afterward, apply routes from
the UI without restarting Streamlit or an already established VPN. The installer
does not configure subnets or add routes. Namespace-sharing deployments do not
require this host helper.

This installs a standalone, root-owned broker and a sudo rule for that broker
only. Streamlit never collects the OS password. The helper accepts inspection,
apply and removal actions; it derives routes from the local gateway's installed
CHILD_SA rather than accepting arbitrary route commands from the UI.

After **Connect tunnel** succeeds, host routing is applied automatically when
enabled. **Start / apply gateway** also attempts reconciliation; if negotiation
is still pending, use Connect tunnel or **Apply host routes** after IPsec is
installed. An existing tunnel does not need restarting to apply host routes.
**Inspect host routes** shows the destination, gateway, interface, preferred
source, ownership, conflicts and verification result.

For the default bridge, the route has this shape:

```text
REMOTE_SUBNET via 172.30.0.2 dev DOCKER_BRIDGE src 172.30.0.1
```

No additional NAT is needed: the host uses its Docker bridge source, already
covered by the negotiated local selector. StrongSwan forwards it through IPsec,
and the peer must route replies through the tunnel. Applications explicitly
bound to a different source address need separate configuration.

Routes are recorded privately under `/var/lib/workerxy-vpn-routing`, tagged with
protocol 242 and metric 42420, and associated with this setup's private owner
token. Stop/disconnect removes matching owned routes; unrelated routes are
preserved. Foreign exact or more-specific routes cause application to fail
without replacing them. Default routes and protected prefixes containing the
peer transport address are refused. Disabling the setting and applying the
gateway removes previously owned routes.

This mode requires rootful Docker on the same Linux host, IPv4 CIDR selectors,
gateway forwarding, and a bridge source included in the negotiated local
selector. It does not configure remote MCP/tool execution hosts, Docker Desktop,
rootless or remote Docker daemons. Namespace-sharing containers use the existing
deployment mode and do not need host routes. Kernel routes are not a boot-time
service: after host reboot, reconnect/apply again. No background SA-loss watcher
removes routes after an unexpected tunnel failure; use the UI's removal control
if necessary. Tunnel negotiation, host routing verification and remote
application reachability are separate results.

The isolated forwarding check is available as
`python tests/vpn_host_routing_smoke.py`. It creates disposable peers and a
simulated host, proves source-preserving UDP forwarding through IPsec, removes
the owned route and checks normal routing returns. It changes neither the real
host's routes nor the configured gateway.

## Requirements

- A Linux Docker host with kernel IPsec/XFRM support.
- Docker Compose with `env_file.required` and health-condition support.
- A reachable IKEv2 peer with matching configuration.
- UDP 500 and UDP 4500 permitted in both directions.
- A local tunnel or a deliberately selected private management bind address for
  remote strongMan access.
- Non-overlapping local, remote, and Docker network ranges.

## Set up from Streamlit

Sign in as an administrator and open **Admin Panel → VPN Setup**. Enter the remote gateway,
both IKE identities, container/local subnet and remote protected subnet. Set the
PSK, strongMan password and RabbitMQ password, then **Save VPN settings**.
IKE and ESP use multi-select algorithm-suite menus rather than free-text edits.
Choose one or more alternatives in preference order. The IKE menu offers eleven
suites and ESP eleven, covering AES-GCM, AES-CBC with SHA-2 and
ChaCha20-Poly1305, with explicit PRF/DH/PFS details. Separate complete proposals
keep AEAD and classic encryption/integrity combinations valid, following the
[strongSwan proposal format](https://docs.strongswan.org/docs/5.9/config/proposals.html).
ESP entries explicitly distinguish PFS groups from no separate PFS exchange.
Existing custom proposals from command-line configuration remain selectable and
are not silently replaced. At least one suite per protocol is required.
Two IKE choices are explicitly labelled legacy compatibility: AES-256-CBC with
SHA-1/PRF SHA-1 and DH group 5 or 2. They match peers that require those settings
without changing the modern default. Selecting them displays a compatibility
warning; see [strongSwan security guidance](https://docs.strongswan.org/docs/latest/howtos/securityRecommendations.html).
The complete proposal list is bounded to 4,096 characters. This applies to the
whole selection, so selecting every offered suite is supported.

IKE identities include a type as well as text. A plain domain-like name is an
FQDN identity. Streamlit provides independent **Local IKE identity type** and
**Remote IKE identity type** selectors: **Automatic**, **FQDN (domain name)** and
**Key ID**. Enter only the value when choosing an explicit type; the saved
StrongSwan configuration receives the required prefix automatically.
If the remote Cisco configuration uses `crypto isakmp identity key-id <name>`,
choose **Key ID** as the Remote IKE identity type and enter `<name>` as its value.
The same text with an FQDN type does not match. Automatic preserves the previous
name/IP behavior and existing advanced syntax. Existing saved `fqdn:`/`keyid:`
values reopen with the corresponding selector and value without duplicating
prefixes. CLI configuration can continue to use those explicit prefixes.
See [strongSwan identity parsing](https://docs.strongswan.org/docs/latest/config/identityParsing.html).
Passwords are masked and cleared after a successful save. Blank fields preserve
existing secrets. The initial tunnel startup action is `none`; select `trap` or
`start` only when that is the intended behavior.

Settings and secret files are stored under `~/.net-deepagent/vpn`, independently
of application source. Administrators may set `WORKERXY_VPN_CONFIG_DIR` on the
server to use another persistent directory. The directory is mode `0700`; files
are `0600`. Public settings contain no password values. The private Compose env
file includes the RabbitMQ password; PSK and strongMan password use secret-file
paths. Never publish or commit that directory.

Use **Validate configuration**, **Refresh gateway status**, **Inspect loaded
connections** and **Inspect active tunnels** to distinguish saved settings,
loaded configuration and established SAs. Saving alone does not reload the
gateway; use **Start / apply gateway** afterwards.
Enable **Allow gateway or tunnel changes**
before starting/applying, connecting, disconnecting or stopping the gateway.
These actions require Docker/Compose access on the Streamlit server. They affect
the `workerxy-vpn` project and may interrupt consumers of that gateway.
Errors do not display rendered secret-bearing configuration or raw Docker output.

### Negotiation progress and logs

Open **Admin Panel → VPN Logs**, beside **VPN Setup**. This tab is always
present for administrators, including before the first connection attempt.
It displays separate **IKE** and **IPsec / CHILD_SA** result indicators. A
successful IKE session with a rejected CHILD_SA is shown as an IPsec failure,
not as a successfully established protected tunnel.

Use **Read recent gateway logs** to inspect a bounded snapshot without
reconnecting. The reader considers the latest 400 gateway messages, filters
daemon diagnostics, selects the latest bootstrap IKE attempt when its start
marker is present, redacts configured secrets and retains at most 200 lines.
Recorded outcomes are labelled as recorded; use **Inspect active tunnels** in
VPN Setup to check current SA state. A snapshot does not start a live follower.
**Clear negotiation log** clears both recent and live-attempt snapshots.

**Start / apply gateway** shows initialization and health results separately
from tunnel establishment. **Connect tunnel** opens a live progress panel with
connection-scoped `swanctl` diagnostics: contacting the peer, negotiated IKE
algorithms, peer authentication, IKE establishment and protected CHILD_SA
establishment. An IKE-only success does not hide a failed CHILD_SA request.

Observation stops when the protected tunnel is established, the client returns
a failure, the 40-second observation deadline is reached, or output bounds are
reached. Stopping the local observer does not stop an established tunnel. A
timeout does not claim the gateway cancelled its independent retries; inspect
active tunnels before retrying. Only the explicit Connect action starts this
observer. Opening/reloading the tab does not reconnect or follow daemon logs.
If automatic startup already initiated the tunnel, inspect active tunnels for
its current state. Recent daemon diagnostics are loaded only by the explicit
**Read recent gateway logs** action.

The UI retains the last attempt's result and up to 200 sanitized lines, with
per-line, total-byte and event bounds. Plain/hex/base64 forms of the configured
secrets and terminal control escapes are removed before display. Oversized
lines are omitted rather than partially exposed. **Clear negotiation log**
removes the session snapshot; saving or applying settings clears stale results.
No negotiation history or log follower is stored in a background service.

Saving does not change a running gateway. **Start / apply gateway** builds and
starts only the gateway; it does not launch another WorkerXY or RabbitMQ process.
It recreates the gateway so replacements of secret files are applied as well.
The tab provides commands using the saved env file for host-side operation.
To deploy the complete VPN stack, use that same command prefix with
`-f docker-compose.vpn.app-ports.yml up -d --build workerxy`; Compose starts its
dependencies and publishes the application ports. Those ports must be free.

An initialized gateway can run idle with `VPN_BOOTSTRAP_ENABLED=false`, without
a peer connection or PSK. Status and tunnel inspection remain available while
the setup form is incomplete. Saving a complete form sets that flag to `true`;
**Start / apply gateway** then loads the configured connection. Startup action
`none` still requires **Connect tunnel** before negotiation begins.

The existing host/Streamlit process does **not** acquire the container's tunnel.
WorkerXY must run with `network_mode: service:vpn-gateway`, as in this Compose
stack. If the gateway is recreated, recreate namespace-sharing consumers too.
Packaged applications should keep Docker control in an operator workflow rather
than mounting the Docker socket merely to enable these buttons.

## Configure from the command line

Copy the example settings and replace every documentation value:

```bash
cp .env.vpn.example .env.vpn
mkdir -p secrets
printf '%s' 'replace-with-a-long-random-psk' > secrets/vpn.psk
printf '%s' 'replace-with-a-strong-admin-password' \
  > secrets/strongman-admin-password
chmod 600 secrets/vpn.psk
chmod 600 secrets/strongman-admin-password
```

The `.env.vpn` file and `secrets/` directory are ignored by Git. The remote peer
must use the inverse traffic selectors: its local subnet is this stack's
`VPN_REMOTE_SUBNET`, and its remote subnet is this stack's `VPN_LOCAL_SUBNET`.

`VPN_LOCAL_SUBNET` defaults to the Docker network used by the gateway. Change
`VPN_LOCAL_SUBNET`, `VPN_DOCKER_SUBNET` and `VPN_GATEWAY_ADDRESS` together if
that range overlaps an existing network. Streamlit derives the Docker subnet
and gateway address from its container/local subnet field. The initial setup UI
supports non-overlapping IPv4 selectors and one PSK bootstrap connection.

### Configuration reference

| Setting | Meaning | Example |
| --- | --- | --- |
| `VPN_REMOTE_ADDRESS` | Reachable address of the remote IKE peer | `203.0.113.10` |
| `VPN_LOCAL_ID` | IKE identity presented by this gateway | `workerxy.example.com` |
| `VPN_REMOTE_ID` | Expected identity of the remote peer | `remote-gateway.example.com` |
| `VPN_LOCAL_SUBNET` | Local traffic selector | `172.30.0.0/24` |
| `VPN_REMOTE_SUBNET` | Remote traffic selector routed through IPsec | `10.20.0.0/16` |
| `VPN_DOCKER_SUBNET` | Docker bridge IPAM subnet | `172.30.0.0/24` |
| `VPN_GATEWAY_ADDRESS` | Gateway container address in that subnet | `172.30.0.2` |
| `VPN_IKE_PROPOSALS` | IKE encryption, PRF, and key exchange | `aes256gcm16-prfsha384-ecp384` |
| `VPN_ESP_PROPOSALS` | Child-SA/ESP proposal | `aes256gcm16-ecp384` |
| `VPN_START_ACTION` | `start`, `trap`, or `none` | `start` |
| `STRONGMAN_PORT` | Host port for the management UI | `1515` |
| `STRONGMAN_BIND_ADDRESS` | Host interface for the management port | `127.0.0.1` |
| `STRONGMAN_ADMIN_USERNAME` | strongMan administrator login | `admin` |
| `RABBITMQ_USER` | RabbitMQ account for this stack | `workerxy` |
| `RABBITMQ_PASSWORD` | RabbitMQ password; replace the example | Random secret |

The PSK is deliberately not an environment setting. Store it only in
`secrets/vpn.psk`. Do not add quotes or a trailing newline when creating it.
The strongMan password is likewise read from
`secrets/strongman-admin-password` and is never placed in Compose environment
metadata.
`VPN_PSK_SOURCE` and `STRONGMAN_PASSWORD_SOURCE` optionally select host-side
secret files outside the repository. The Streamlit workflow sets these paths
automatically; their defaults remain the files shown above.

The peer must use reversed traffic selectors. With the examples above, its
local selector is `10.20.0.0/16` and remote selector is `172.30.0.0/24`.

## Start and inspect

```bash
docker compose --env-file .env.vpn -f docker-compose.vpn.yml \
  -f docker-compose.vpn.app-ports.yml up -d --build
docker compose -f docker-compose.vpn.yml exec vpn-gateway swanctl --list-conns
docker compose -f docker-compose.vpn.yml exec vpn-gateway swanctl --list-sas
docker compose -f docker-compose.vpn.yml logs -f vpn-gateway
```

Open the native StrongSwan management interface at:

```text
http://127.0.0.1:1515
```

Sign in with `STRONGMAN_ADMIN_USERNAME` and the password stored in
`secrets/strongman-admin-password`. The SQLite database, credential-encryption
keys, uploaded credentials, and managed connection definitions persist in the
`strongman_data` Docker volume.

That address is local to the Docker host. For a remote browser, use an SSH
tunnel or explicitly bind to an authorized management interface and restrict
access there. It is independent of Streamlit's listen address.

strongMan is the interactive management interface for connections created in
the browser. The environment-rendered `workerxy-site-to-site` connection is a
bootstrap connection loaded directly by `swanctl`; it remains controlled by
`.env.vpn` and `secrets/vpn.psk` rather than by strongMan.

A healthy gateway means the daemon and control socket are operational; it does
not guarantee that a peer has established an IPsec SA. `--list-conns` confirms
configuration loading, while `--list-sas` shows active IKE and CHILD SAs.

After the CHILD_SA is established, test an actual address in the remote subnet:

```bash
docker compose -f docker-compose.vpn.yml exec workerxy \
  ping -c 3 10.20.0.10
```

To load the connection without immediately initiating it, set
`VPN_START_ACTION=none`. Initiate and terminate it manually with:

```bash
docker compose -f docker-compose.vpn.yml exec vpn-gateway \
  swanctl --initiate --child protected-subnets
docker compose -f docker-compose.vpn.yml exec vpn-gateway \
  swanctl --terminate --child protected-subnets
```

After changing `.env.vpn` or the PSK, recreate the gateway and WorkerXY because
environment variables and Docker secrets are applied when containers start:

```bash
docker compose --env-file .env.vpn -f docker-compose.vpn.yml up -d \
  --force-recreate vpn-gateway workerxy
```

## Compose another service through the gateway

Add the service to the same Compose project and share the gateway namespace:

```yaml
services:
  another-network-tool:
    image: example/network-tool:1.0
    network_mode: "service:vpn-gateway"
    depends_on:
      vpn-gateway:
        condition: service_healthy
```

Such a service cannot declare its own `ports` or `networks`; publish required
ports on `vpn-gateway`. Services that do not need remote-network access should
remain on ordinary Compose networks.

The namespace-sharing service must not declare `ports`, `networks`, or a
competing `network_mode`. Add required published ports to `vpn-gateway`.

## Stop or remove the stack

Stop containers while retaining RabbitMQ data:

```bash
docker compose -f docker-compose.vpn.yml stop
```

Remove containers and the network while retaining the named RabbitMQ volume:

```bash
docker compose -f docker-compose.vpn.yml down
```

The standard `docker-compose.yml` deployment remains independent and works
without StrongSwan.

## Troubleshooting

### Configuration loads but no tunnel appears

- Confirm `VPN_START_ACTION=start`, or initiate the child manually.
- Verify UDP 500 and 4500 reach both peers.
- Compare local and remote identities on both peers.
- Confirm both sides use reversed, identical traffic selectors.
- Compare IKE and ESP proposals.
- Inspect `docker compose -f docker-compose.vpn.yml logs vpn-gateway`.

### Tunnel establishes but remote hosts are unreachable

- Verify the target is inside `VPN_REMOTE_SUBNET`.
- Check remote firewall rules and return routing to `VPN_LOCAL_SUBNET`.
- Inspect CHILD_SA byte counters with `swanctl --list-sas`.
- Check for overlapping Docker, LAN, and remote subnets.
- Remember that ICMP may be blocked while application traffic is allowed.

### Gateway is unhealthy

- Confirm `secrets/vpn.psk` exists, is readable, and is not empty.
- Confirm `secrets/strongman-admin-password` exists and is not empty.
- Validate Compose with:

  ```bash
  docker compose --env-file .env.vpn -f docker-compose.vpn.yml config
  ```

- Confirm the host kernel supports XFRM and permits `NET_ADMIN`.

### Management page is unavailable

- Check `STRONGMAN_BIND_ADDRESS`; the default loopback listener requires a
  tunnel for a remote client.
- Run `docker compose -f docker-compose.vpn.yml logs vpn-gateway` and check the
  Gunicorn startup and Django migration output.
- Run `/usr/local/bin/strongswan-healthcheck` inside the gateway.

## Security and host requirements

- Do not commit `.env.vpn`, PSKs, private keys, or certificates.
- Do not expose TCP 1515 directly to the public internet. Restrict it using a
  host firewall, reverse proxy, or private management network.
- The gateway receives `NET_ADMIN`; WorkerXY does not.
- UDP 500 and UDP 4500 must be allowed through host and upstream firewalls.
- The Docker host kernel must provide IPsec/XFRM support. Linux Docker hosts are
  recommended; Docker Desktop networking is not equivalent.
- Change the example RabbitMQ password before deployment.
- If the peers cannot agree, compare identities, traffic selectors, IKE/ESP
  proposals, NAT/firewall behavior, and clock synchronization on both sides.

Certificate authentication and multiple peer snippets can be layered onto the
same gateway later without introducing UI concerns into this component.

## Verification record (2026-11-16)

The reviewed gateway and Streamlit setup pass **65 automated tests**, covering
administrator access, save/reload, private file modes, masked/cleared secrets,
literal Compose values (including quotes, dollars and trailing backslashes),
subnet/IPAM consistency, explicit operations and the existing Streamlit import
contract. Algorithm-selector tests also cover ordered fallback persistence,
preservation of saved custom proposals, a select-all save and empty/oversized
selection rejection. Length errors are distinct from invalid syntax.
Connection failures also test fixed, content-free identity, authentication,
proposal, selector and reachability messages, without exposing raw output or
secrets. Streamlit import and launcher regression checks are included.
Identity selectors are tested for mixed local/remote types, save/reload,
empty-value rejection and preservation of existing automatic/advanced syntax.
Negotiation tests cover live pipe fragments, redaction, hung partial lines,
output bounds, failure/timeout display, success stopping, client cleanup on
interrupted observation and UI snapshot rerenders without repeated connection.
The actual Admin Panel page is exercised with test-owned accounts/stores: Logs
is visible before an attempt; recent and live output render in that tab; IKE
success/IPsec rejection remain distinct; clearing/rerendering never reconnects.
The Compose test uses the installed CLI, not a YAML-only substitute.
The additional idle-mode check verifies inspection before a PSK is configured,
the transition to saved peer settings and preservation of existing setup.

The gateway image builds successfully with the pinned strongMan archive checksum.
An isolated Docker smoke check passes VICI readiness, bootstrap loading,
administrator password verification, login/static assets, four consecutive
restarts with preserved database/keys and a zero-exit shutdown. This caught and
fixed a stale-socket restart race and the missing static-file WSGI wrapper.
The smoke configuration offers every catalogued IKE and ESP suite to the actual
gateway loader. Negotiation still depends on the peer and ESP kernel support;
loading proposals is not proof of a live SA for every suite.

To reproduce the container check on a Linux Docker host:

```bash
docker build -t workerxy-strongswan:vpn-setup-check docker/strongswan
python tests/vpn_gateway_smoke.py
python tests/vpn_gateway_smoke.py --idle
python tests/vpn_gateway_smoke.py --typed-identities
python tests/vpn_negotiation_smoke.py
```

The smoke container uses synthetic secrets, no host ports and `--network none`;
it cannot negotiate with a real remote peer. Real IKE/CHILD SA establishment,
remote traffic and the complete WorkerXY namespace-sharing stack remain live
acceptance checks. Existing containers are not changed by the smoke check.

2026-11-17: the idle mode also passed four isolated persistent restarts and clean
shutdown. At the operator's request, the persistent `workerxy-vpn-gateway` was
started from private bootstrap files under `~/.net-deepagent/vpn`. It reports
healthy at `172.30.0.2`, with no loaded connection or SA. Management listens on
host loopback port 1515; the existing host Streamlit remained available on 8501.

The separate two-peer negotiation smoke check creates two disposable gateways
on an internal Docker network with synthetic secrets and no published ports.
It verifies successful streamed CHILD_SA establishment, that observation stops,
and that protected-subnet UDP traffic remains usable afterwards. It never
changes the operator's live gateway, peer or saved settings.
