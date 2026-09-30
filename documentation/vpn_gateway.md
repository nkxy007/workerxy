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
│  StrongSwan (charon + swanctl)    WorkerXY                │
│  installs IPsec/XFRM policies     shares this namespace   │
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
`vpn-gateway`; this is why it publishes WorkerXY ports 8000, 8001, and 8501 in
addition to the IPsec ports.

## Requirements

- A Linux Docker host with kernel IPsec/XFRM support.
- Docker Compose with `env_file.required` and health-condition support.
- A reachable IKEv2 peer with matching configuration.
- UDP 500 and UDP 4500 permitted in both directions.
- Non-overlapping local, remote, and Docker network ranges.

## Configure

Copy the example settings and replace every documentation value:

```bash
cp .env.vpn.example .env.vpn
mkdir -p secrets
printf '%s' 'replace-with-a-long-random-psk' > secrets/vpn.psk
chmod 600 secrets/vpn.psk
```

The `.env.vpn` file and `secrets/` directory are ignored by Git. The remote peer
must use the inverse traffic selectors: its local subnet is this stack's
`VPN_REMOTE_SUBNET`, and its remote subnet is this stack's `VPN_LOCAL_SUBNET`.

`VPN_LOCAL_SUBNET` defaults to the Docker network used by the gateway. Change
both the environment setting and the `vpn-edge` IPAM subnet in
`docker-compose.vpn.yml` if that range overlaps an existing network.

### Configuration reference

| Setting | Meaning | Example |
| --- | --- | --- |
| `VPN_REMOTE_ADDRESS` | Reachable address of the remote IKE peer | `203.0.113.10` |
| `VPN_LOCAL_ID` | IKE identity presented by this gateway | `workerxy.example.com` |
| `VPN_REMOTE_ID` | Expected identity of the remote peer | `remote-gateway.example.com` |
| `VPN_LOCAL_SUBNET` | Local traffic selector | `172.30.0.0/24` |
| `VPN_REMOTE_SUBNET` | Remote traffic selector routed through IPsec | `10.20.0.0/16` |
| `VPN_IKE_PROPOSALS` | IKE encryption, PRF, and key exchange | `aes256gcm16-prfsha384-ecp384` |
| `VPN_ESP_PROPOSALS` | Child-SA/ESP proposal | `aes256gcm16-ecp384` |
| `VPN_START_ACTION` | `start`, `trap`, or `none` | `start` |
| `RABBITMQ_USER` | RabbitMQ account for this stack | `workerxy` |
| `RABBITMQ_PASSWORD` | RabbitMQ password; replace the example | Random secret |

The PSK is deliberately not an environment setting. Store it only in
`secrets/vpn.psk`. Do not add quotes or a trailing newline when creating it.

The peer must use reversed traffic selectors. With the examples above, its
local selector is `10.20.0.0/16` and remote selector is `172.30.0.0/24`.

## Start and inspect

```bash
docker compose --env-file .env.vpn -f docker-compose.vpn.yml up -d --build
docker compose -f docker-compose.vpn.yml exec vpn-gateway swanctl --list-conns
docker compose -f docker-compose.vpn.yml exec vpn-gateway swanctl --list-sas
docker compose -f docker-compose.vpn.yml logs -f vpn-gateway
```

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
- Validate Compose with:

  ```bash
  docker compose --env-file .env.vpn -f docker-compose.vpn.yml config
  ```

- Confirm the host kernel supports XFRM and permits `NET_ADMIN`.

## Security and host requirements

- Do not commit `.env.vpn`, PSKs, private keys, or certificates.
- The gateway receives `NET_ADMIN`; WorkerXY does not.
- UDP 500 and UDP 4500 must be allowed through host and upstream firewalls.
- The Docker host kernel must provide IPsec/XFRM support. Linux Docker hosts are
  recommended; Docker Desktop networking is not equivalent.
- Change the example RabbitMQ password before deployment.
- If the peers cannot agree, compare identities, traffic selectors, IKE/ESP
  proposals, NAT/firewall behavior, and clock synchronization on both sides.

Certificate authentication and multiple peer snippets can be layered onto the
same gateway later without introducing UI concerns into this component.
