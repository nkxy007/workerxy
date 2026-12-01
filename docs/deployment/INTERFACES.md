# Standalone CLI, enhanced TUI and Streamlit containers

`compose.interfaces.yaml` belongs to WorkerXY and is independent of the NOC
Compose stack. It reuses the existing WorkerXY CLI and Streamlit application;
the enhanced TUI runs through `workerxy cli --multi-user --tui-enhanced`, which
attaches the real agent and event bus. This is not the dashboard-only `workerxy tui`
entrypoint. No NOC, Keycloak or Ollama container is started by this Compose file.

The CLI image contains the pinned WorkerXY wheel and core dependencies. The TUI
and Streamlit images share that base and add their own hash-locked extras. No
Playwright browser, GPU library or model weight is included. Optional images are
built/downloaded only when selected. All frontends use the baked-in installed
SDK; no checkout or `.env` source file is mounted into an application.

## Build selected images

Builder prerequisites: Linux amd64, Docker with Buildx/OCI image store, Python
3.12+, uv and the pinned Git object recorded in `docker/interfaces/source.json`.
Installation hosts need Docker/Compose and standard shell tools, not Python or uv.

```sh
python3 scripts/build-interface-images.py --output /tmp/workerxy-cli-release
# Explicit optional interfaces:
python3 scripts/build-interface-images.py --output /tmp/workerxy-all-interfaces \
  --with-tui --with-streamlit
```

The builder exports only the pinned Git revision for the wheel. Unrelated working
edits, development data and credentials are not build inputs. An existing normal
wheel can be supplied using `--wheel PATH`; its pinned checksum is mandatory.
Outputs include OCI archives, source/image identities, the launcher/Compose file
and SHA256SUMS. No registry push or release publication is performed.

## Install and select an interface

Verify downloaded artifacts against checksums obtained from a trusted release
channel, then load only their supplied, selected OCI archives. Set the real
immutable image digests from `build.json` below; placeholder values are deliberately
not runnable. The local image policy is `never`, so a missing optional image is
refused instead of silently downloading another image.

```sh
docker load -i /path/to/verified/cli.oci.tar
# Only for the interfaces you explicitly requested:
docker load -i /path/to/verified/tui.oci.tar
docker load -i /path/to/verified/streamlit.oci.tar

./scripts/workerxy-interfaces configure \
  --cli-image sha256:VERIFIED_CLI_DIGEST \
  --tui-image sha256:VERIFIED_TUI_DIGEST \
  --streamlit-image sha256:VERIFIED_STREAMLIT_DIGEST
./scripts/workerxy-interfaces initialize
```

Omit either optional image flag when it is not needed. Configuration is private
and is never sourced as shell code. Data defaults to `~/.net-agent/interfaces`;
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
./scripts/workerxy-interfaces cli --model YOUR_CONFIGURED_MODEL
./scripts/workerxy-interfaces tui --model YOUR_CONFIGURED_MODEL
./scripts/workerxy-interfaces streamlit
./scripts/workerxy-interfaces status
./scripts/workerxy-interfaces down
```

CLI/TUI are interactive `run --rm` clients. Streamlit is a persistent service at
`http://127.0.0.1:8501`; its existing embedded voice server is published at
`http://127.0.0.1:8765`. No second voice process is added. Both host publications
are loopback-only; use an SSH tunnel for remote access. The existing Streamlit
voice link uses HTTP and port 8765; externally exposed HTTPS/SSO requires a
separately configured matching proxy/origin and is not silently enabled here.

Each selected frontend starts only its initializer, private MCP and RabbitMQ
dependencies. Neither dependency publishes a host port. Services run with bounded
resources; applications are non-root, read-only and have no Docker socket or extra
capabilities. One active frontend owns each data root, preventing duplicate
scheduled consumers against shared state. Stop it before switching, or use a
separate data root AND Compose project for an independent installation.

`down` preserves home data, provider files, signing keys and the broker volume.
The `home` directory contains the SDK's `.net-deepagent` stores; do not mount a
development home or the NOC installation there. Archive the private data root and
RabbitMQ data consistently before moving installations. Explicit `down --volumes`
through direct Compose is destructive to broker data and is not exposed by the
launcher. Existing `docker-compose.yml` and root `Dockerfile` remain legacy source
development workflows; use this separate file for the pinned interface deployment.
