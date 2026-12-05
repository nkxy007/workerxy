# One WorkerXY image: CLI, enhanced TUI, Streamlit and headless

`compose.interfaces.yaml` belongs to WorkerXY and is independent of the NOC
Compose stack. It reuses the existing WorkerXY CLI and Streamlit application;
the enhanced TUI runs through `workerxy cli --multi-user --tui-enhanced`, which
attaches the real agent and event bus. This is not the dashboard-only `workerxy tui`
entrypoint. No NOC, Keycloak or Ollama container is started by this Compose file.

The single `workerxy-interfaces` image contains the pinned WorkerXY wheel and both
hash-locked UI dependency sets. Select `--cli`, `--tui`, `--streamlit` or
`--headless` at startup; positional mode names are also accepted. Selecting a
mode starts only that frontend, not all four. No Playwright browser, GPU library
or model weight is included. All modes use the baked-in SDK; no checkout or
`.env` source file is mounted into an application. MCP and initialization reuse
this same image; RabbitMQ remains a separate vendor image.

## Build the combined image

Builder prerequisites: Linux amd64, Docker with Buildx/OCI image store, Python
3.12+, uv and the pinned Git object recorded in `docker/interfaces/source.json`.
Installation hosts need Docker/Compose and standard shell tools, not Python or uv.

```sh
python3 scripts/build-interface-images.py --output /tmp/workerxy-interface-release
```

The builder exports only the pinned Git revision for the wheel. Unrelated working
edits, development data and credentials are not build inputs. An existing normal
wheel can be supplied using `--wheel PATH`; its pinned checksum is mandatory.
Outputs include one `interfaces.oci.tar` archive, source/image identities, the
launcher/Compose file and SHA256SUMS. No registry push or release publication is performed.

## Install and select an interface

Verify downloaded artifacts against checksums obtained from a trusted release
channel. Use the immutable digest from `build.json`; the placeholder is deliberately
not runnable. All services reuse this digest. The image pull policy is `never`.

```sh
docker load -i /path/to/verified/interfaces.oci.tar
./scripts/workerxy-interfaces configure --image sha256:VERIFIED_INTERFACE_DIGEST
./scripts/workerxy-interfaces initialize
```

Configuration is private and is never sourced as shell code. Data defaults to `~/.net-agent/interfaces`;
set `WORKERXY_INTERFACES_DATA_ROOT` to an absolute private alternative before every
launcher command. Configure as the non-root Docker installation owner. Existing
configuration is not overwritten; unmarked legacy data is not adopted or migrated.

The one-shot initializer creates roles, a single password-protected `admin`,
persistent voice signing material, a private RabbitMQ account/vhost, and the
private MCP registry. Read the initial password locally from
`~/.net-agent/interfaces/admin-password`. It is not mounted into the frontends,
printed in container logs, or embedded in any image. Provider files belong in
`~/.net-agent/interfaces/providers` using existing CredentialsHelper aliases,
for example `OPENAI_KEY` or `GEMINI_KEY`; keep each file mode 0600. No key is
needed to render Streamlit's login screen. Real tasks need the relevant provider.

```sh
./scripts/workerxy-interfaces --cli --model YOUR_CONFIGURED_MODEL
./scripts/workerxy-interfaces --tui --model YOUR_CONFIGURED_MODEL
./scripts/workerxy-interfaces --streamlit
./scripts/workerxy-interfaces status
./scripts/workerxy-interfaces down
```

Headless mode preserves the existing `workerxy headless` RabbitMQ job listener,
without a terminal UI or Streamlit. It uses the same private broker and MCP.
Pass the existing agent/model options through the launcher:

```sh
./scripts/workerxy-interfaces --headless --agent net-agent --model YOUR_CONFIGURED_MODEL
```

This runs in the foreground without a TTY; stop with Ctrl+C. For a background
worker using the SDK's default options:

```sh
docker compose --env-file "$HOME/.net-agent/interfaces/compose.env" \
  -f compose.interfaces.yaml --profile headless up -d headless
```

Headless keeps the existing unattended/auto-approval semantics. A2A flags remain
available, but no A2A host port is published by default. Provider credentials are
needed for actual jobs. `--headless --help` lists SDK options without model calls.

CLI/TUI are interactive `run --rm` clients. Streamlit is a persistent service at
`http://127.0.0.1:8501`; its existing embedded voice server is published at
`http://127.0.0.1:8765`. No second voice process is added. Both host publications
are loopback-only; use an SSH tunnel for remote access. The existing Streamlit
voice link uses HTTP and port 8765; externally exposed HTTPS/SSO requires a
separately configured matching proxy/origin and is not silently enabled here.

Each selected mode starts only its initializer, private MCP and RabbitMQ
dependencies. Neither dependency publishes a host port. Services run with bounded
resources; applications are non-root, read-only and have no Docker socket or extra
capabilities. One active mode owns each data root, preventing duplicate
scheduled consumers against shared state. Stop it before switching, or use a
separate data root AND Compose project for an independent installation.

`down` preserves home data, provider files, signing keys and the broker volume.
The `home` directory contains the SDK's `.net-deepagent` stores; do not mount a
development home or the NOC installation there. Archive the private data root and
RabbitMQ data consistently before moving installations. Explicit `down --volumes`
through direct Compose is destructive to broker data and is not exposed by the
launcher. Existing `docker-compose.yml` and root `Dockerfile` remain legacy source
development workflows; use this separate file for the pinned interface deployment.

## Credential JSON compatibility

The shared loader accepts `providers/creds.json` as well as individual allowlisted
credential files. Individual files override matching JSON credentials and aliases.
If the provider directory is empty, the existing shared
`home/.net-deepagent/creds.json` is supported. Set
`CREDENTIALS_LEGACY_FALLBACK=false` in the owned Compose environment to require
scoped inputs exclusively. Populated provider directories do not inherit home
secrets. Keep credential files owned by the installation owner and mode 0600.
Restart frontend and MCP processes after file-content changes; changed Compose
environment/mount settings require recreation. Credentials remain outside images.
This source pin requires a new image build; previous image receipts are historical.
