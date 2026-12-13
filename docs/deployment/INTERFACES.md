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
./scripts/workerxy-interfaces credentials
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

CLI/TUI are interactive `run --rm` clients. Streamlit runs in the background.
Open `http://<docker-host>:8501` using the host's IP address or DNS name.
Sign in and click **Open Voice Interface**. The embedded server starts after
agent initialization. The link uses the same host on port 8765 and includes a
private session token. Opening the bare voice URL without a token returns 401.

Docker publishes both ports on all interfaces by default. Use direct HTTP only
on trusted networks. To restrict both ports to the host, set
`STREAMLIT_PORT=127.0.0.1:8501` and `VOICE_PORT=127.0.0.1:8765` in the installation's
`compose.env` and rerun `./scripts/workerxy-interfaces streamlit`.

Browsers require HTTPS or localhost for microphone and screen access. For those
features on a remote HTTP installation, run
`ssh -N -L 8501:127.0.0.1:8501 -L 8765:127.0.0.1:8765 user@host` on your workstation
and open `http://127.0.0.1:8501` there.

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

## Credential onboarding

After `configure` and `initialize`, use the packaged wizard:

```sh
./scripts/workerxy-interfaces credentials
```

It runs a setup-only, non-root container using the same interface image. Only the
owned installation directory is writable; there is no Docker socket, published
port, model-provider request or automatic startup of MCP/broker/frontends. Its
outbound network is used only when the operator selects HashiCorp Vault. Normal
frontends and MCP retain read-only provider mounts.

Choose JSON files, local encrypted Vault, or an existing HashiCorp KV v2 source.
Credential values use hidden prompts; configured fields are retained and missing
fields can be skipped. JSON is written to `providers/creds.json` with mode 0600.
The wizard preserves existing individual-file overrides and the supported home
JSON fallback. It never regenerates accounts, voice keys or broker credentials.

For file-based editing without interactive prompts:

```sh
./scripts/workerxy-interfaces credentials --template
```

This creates all supported provider/device credential fields without clearing
existing values or changing an existing Vault source. Edit its existing fields,
then rerun the wizard if you want to encrypt/upload them. Individual credential
files retain precedence; edit those files if they supply the value you want to
change. Invalid existing JSON is refused rather than silently replaced.

Local Vault uses the existing salt + Fernet format. The wizard stages private
Vault/password files under `providers/.vault-*` and records their container paths
in `compose.env`. Password files are necessary for unattended startup and must be
protected with the Vault itself. HashiCorp setup saves its token in a private file
and records URL/mount/path/namespace/CA settings. A provider CA file can be supplied
as `/run/provider-credentials/ca.pem`. TLS verification stays enabled.

HashiCorp can use existing secrets with a read-only token. Optional upload needs
read/create/update access: it merges credential fields, preserves unrelated
remote values and uses the current KV version to reject concurrent changes.
After provisioning, rerun setup with a read-only runtime token. Vault connectivity
is checked before selecting it as the active source; failed setup does not switch
to an unverified backend. The wizard offers plaintext JSON removal only after
successful selection. Existing individual credential files are never deleted.

The source choice is shared by frontend and MCP through the private `compose.env`.
After rotating file contents, restart both processes. After changing source or
connection settings, recreate them; for example, stop the active frontend, then:

```sh
docker compose --env-file "$HOME/.net-agent/interfaces/compose.env" \
  -f compose.interfaces.yaml up -d --no-deps --wait mcp
# Relaunch your chosen frontend, e.g.:
./scripts/workerxy-interfaces --cli --model YOUR_CONFIGURED_MODEL
```

The interactive source-installation wizard remains available as `workerxy init`.
Use `workerxy init --credentials-only` to collect/seal source-installation
credentials without starting background services or changing preferences. Its
default JSON path remains `~/.net-deepagent/creds.json`; packaged installations
should use the launcher command above to target the correct provider directory.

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

## Vault and environment sources in containers

Set `CREDENTIALS_SOURCE` in the installation's private `compose.env` to one of
`files` (default), `local-vault`, `hashicorp`, or `environment`. The application
receives this as `WORKERXY_CREDENTIALS_BACKEND`. This is an explicit source choice:
Vault modes do not merge or fall back to JSON. Invalid selection, decryption,
authentication, TLS or secret-read errors stop startup with a value-free error.
Existing source launches without these variables retain the original helper flags
and interactive Vault behavior. Container startup never prompts for passwords.

For NOC, source and connection settings can be overridden per service with the
`NOC_`, `VOICE_`, or `MCP_` prefix, for example `NOC_CREDENTIALS_SOURCE=hashicorp`
and `NOC_VAULT_PATH=applications/noc`. Unprefixed settings apply to all services.
Each service's read-only provider mount remains separate. For standalone interfaces,
use the unprefixed settings in `~/.net-agent/interfaces/compose.env`; the frontend
and its MCP process share that installation's scoped provider directory.

### Existing encrypted local Vault

The original `~/.creds.vault` format (16-byte salt followed by Fernet ciphertext,
PBKDF2-HMAC-SHA256 with the existing iteration count) is read without conversion.
Copy that encrypted file to `providers/<service>/.creds.vault`, and securely place
its unlocking password in `providers/<service>/VAULT_PASSWORD`. For standalone
interfaces, the corresponding directory is simply `providers/`. Files must be
regular, readable by the installation UID, and mode 0600. Symlink inputs and
files writable by other users are rejected. Password files may have a final line
ending; leading/trailing spaces in the password itself are preserved.

```dotenv
CREDENTIALS_SOURCE=local-vault
```

Defaults inside the container are `/run/provider-credentials/.creds.vault` and
`/run/provider-credentials/VAULT_PASSWORD`. To use the existing shared home vault,
place it at `INSTALL_ROOT/home/.creds.vault` and set
`LOCAL_VAULT_FILE=/data/home/.creds.vault`. `LOCAL_VAULT_PASSWORD_FILE` may reference
another already-mounted private file. These are container paths, not host paths.
The password is never supplied in Compose, process arguments or an image.

### HashiCorp Vault

Use an existing reachable HashiCorp Vault KV v2 mount. This option does not start
a Vault server, dev server or sidecar. Securely place a read-scoped token in each
selected service's `providers/<service>/VAULT_TOKEN` (standalone: `providers/VAULT_TOKEN`),
mode 0600. Configure only non-secret values in `compose.env`:

```dotenv
CREDENTIALS_SOURCE=hashicorp
VAULT_ADDR=https://vault.example.com:8200
VAULT_MOUNT=secret
VAULT_PATH=workerxy
VAULT_TIMEOUT=10
```

A minimal policy for these example settings grants `read` on
`secret/data/workerxy`; the loader does not require token lookup or administrative
permissions. `VAULT_NAMESPACE` optionally selects an enterprise namespace.
System CA trust and certificate verification are enabled. For a private CA, copy
its certificate into each selected provider directory and set
`VAULT_CACERT=/run/provider-credentials/ca.pem`. Verification is never disabled.
Use HTTPS outside isolated development networks; HTTP addresses remain supported
for development. The timeout is in seconds, greater than zero and at most 120;
redirects are not followed. `VAULT_TOKEN_FILE` can reference another already-mounted
private token file. Direct SDK callers also retain `VAULT_TOKEN` environment
support; the packaged Compose path uses file references, never a literal token.

The token must be renewed or replaced externally before it expires. This loader
reads credentials at process startup; it does not promise automatic lease renewal
or live provider-key rotation. After updating file contents, restart affected
processes. After changing the selected source or Compose settings, recreate them
using the owned Compose environment and the applicable profile files.

### Environment source and verification

`CREDENTIALS_SOURCE=environment` reads the supported credential names from the
process environment, with the same aliases and validation as file/Vault sources.
It never opens JSON or Vault files. Compose intentionally does not forward shell
API keys automatically; use a privately managed deployment override or a secret
injector if this source is selected. Existing installer-owned persistent secrets
remain protected from conflicting provider values in every mode.

All sources use the same supported integration/provider names and alias rules.
Unknown fields in compatible JSON/Vault data produce a value-free warning;
malformed values and conflicting aliases fail startup. Logs contain the selected
source kind and credential count, never values. A loaded-source event confirms
loading, not that a provider will accept a key. No model request is needed for
credential-loading checks.

The existing `--hashicorp` flag remains supported by `--cli`, `--tui` and
`--headless`: it selects the HashiCorp source before agent startup, using the
mounted token and configured Vault connection. It conflicts visibly with an
explicit `local-vault` or `environment` selection. Setting
`CREDENTIALS_SOURCE=hashicorp` in the owned environment remains the preferred way
to select the same source for both the frontend and its MCP dependency.

## MCP utilities and session-close compatibility

The combined image installs the shared `config/mcp_runtime_tools.json` command
contract, including network/DNS/HTTP/SSH and packet-analysis utilities. Image
builds and startup check the required commands. The same source-specific MCP
1.30.0 transport backport used by NOC is applied during the build and recorded at
`/opt/workerxy-interfaces/mcp-transport-patch.json`. Stateful HTTP/SSE behavior
is preserved; normal close races are fixed without hiding unexpected errors.
Shell nonzero exits and timeouts are MCP errors and cancelled subprocesses are
reaped. No Docker socket or new application capabilities are granted. Cloud
CLIs run on the remote SSH management endpoint; live capture/raw scan operations
still require appropriate kernel/network permissions.

The image resolves arbitrary non-root installation UIDs through private NSS
records in `/tmp/workerxy-identity`, backed by `libnss-wrapper`. This permits
OpenSSH account/home lookup when the configured host owner differs from image
UID 10001. Kernel UID/GID and immutable `/etc/passwd` are unchanged; no per-host
image rebuild or privileged startup is needed.
