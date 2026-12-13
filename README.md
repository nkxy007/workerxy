# 🤖 WorkerXY

**The Ultimate AI Copilot for Network Operations & Automation.**

WorkerXY is a high-performance, agentic AI system designed to streamline network diagnostics, cloud management, and datacenter operations. From troubleshooting network and systems drifts to managing global AWS clusters, WorkerXY is your specialist operational companion.

**Start here:** [Docker quick start](#quick-start-docker) · [Detailed deployment guide](docs/deployment/INTERFACES.md) · [CLI/TUI options](#5-start-the-cli-or-choose-another-interface)

<div align="center">

![WorkerXY Dashboard](screenshots/workerxy_page.png)

</div>

---

## Quick start: Docker

This walkthrough takes you from a source clone to a working **CLI, enhanced TUI,
Streamlit or headless worker** on one Linux machine. You need only this repository
for these interfaces. The separate [NOC web UI](https://github.com/nkxy007/workerxy-ui)
has its own deployment.

One `workerxy-interfaces` image supplies all four modes. Choose one mode at a time;
the launcher starts its private MCP tools service and RabbitMQ automatically.
MCP reuses the same image; RabbitMQ uses a separate pinned vendor image. This
deployment does not start NOC, Keycloak or Ollama, or download model weights.
RabbitMQ is downloaded by its pinned digest on first start if it is not already
available locally.

### 1. Prepare the machine

For building and running on the same machine, install:

- Linux on **amd64/x86-64**.
- Git, **Python 3.12+** and [uv](https://docs.astral.sh/uv/getting-started/installation/).
- [Docker Engine](https://docs.docker.com/engine/install/ubuntu/) **29+** with the
  containerd image store, Buildx and the Docker Compose plugin (**2.24+**).
- API credentials for the model providers you will use.

Run Docker as your normal installation user with Docker access. On a new Docker
installation, follow Docker's group setup instructions and log out/in if needed.
Check the tools before continuing:

```sh
docker info
docker buildx version
docker compose version
python3 --version
uv --version
```

Allow several GB of free disk space for build intermediates as well as the final
image. A separate machine that only runs a prebuilt bundle needs Docker/Compose
and standard Linux shell tools; it does not need Python, uv or the source clone.

### 2. Clone and build the image bundle

```sh
git clone https://github.com/nkxy007/workerxy.git
cd workerxy

# Choose a NEW output directory outside the source checkout.
workerxy_bundle="$HOME/workerxy-builds/interfaces-$(date +%Y%m%d-%H%M%S)"
python3 scripts/build-interface-images.py --output "$workerxy_bundle"
```

The build installs the SDK revision and dependency locks recorded in
`docker/interfaces/source.json`. It does not package your local credentials,
conversation history or unrelated working changes. Editing source files does not
automatically update that pin; see the [packaging guide](docs/deployment/INTERFACES.md).

The output directory contains `interfaces.oci.tar`, `build.json`, `SHA256SUMS`,
`compose.interfaces.yaml` and `scripts/workerxy-interfaces`. **Keep this bundle
together**: its launcher uses the Compose file beside it. The builder also loads
the image into the local Docker image store.

To use another Linux Docker host, copy the entire bundle there. In a new shell,
set `workerxy_bundle` to its location before following the next step. For a
downloaded bundle, obtain its checksums/image identity from a trusted release
channel before loading it.

### 3. Verify, configure and initialize

From the generated bundle, run:

```sh
cd "$workerxy_bundle"
sha256sum --check SHA256SUMS

# Required on another host; also safe if the builder already loaded this image.
docker load -i interfaces.oci.tar

# Read the bundle's exact image digest instead of selecting a cached image tag.
workerxy_image="$(awk -F '"' '/"manifest_digest"/ {print $4}' build.json)"
./scripts/workerxy-interfaces configure --image "$workerxy_image"
./scripts/workerxy-interfaces initialize
```

Initialization creates a private installation at `~/.net-agent/interfaces`, with
its own accounts, keys and empty application stores. It creates the initial
**`admin`** user. Read its generated password privately on the installation host:

```sh
cat "$HOME/.net-agent/interfaces/admin-password"
```

Use this account for CLI/TUI and Streamlit login. These are WorkerXY application
credentials, separate from your Linux account and model-provider API keys.
`configure` refuses to overwrite an existing installation configuration.

### 4. Configure credentials with the built-in wizard

```sh
./scripts/workerxy-interfaces credentials
```

The setup container runs the credential wizard from the installed image. You do
not need Python on the installation host. Choose where WorkerXY should load its
credentials:

1. **JSON files** — enter missing provider/device credentials in hidden prompts.
   The wizard creates `~/.net-agent/interfaces/providers/creds.json` with private
   permissions. Press Enter to skip fields you do not need.
2. **Local encrypted Vault** — encrypt the collected credentials in the existing
   WorkerXY Vault format. The wizard records the Vault and private password-file
   paths automatically; container startup uses that file without prompting.
3. **HashiCorp Vault** — connect to an existing KV v2 mount using its URL, secret
   path and token. Read existing credentials, or explicitly choose to upload local
   credentials. Upload requires read/create/update permissions; normal operation
   needs only read access. Existing unrelated remote fields are preserved.

Existing values are kept. Account initialization and credential setup are
separate: this command does not reset users, runtime keys or application state,
and does not launch MCP, RabbitMQ or an agent. The selected source is saved for
both the frontend and MCP. Local Vault passwords and Vault tokens live in private
files under `providers/`; protect the entire installation directory.

If you prefer to fill a file yourself, generate the full credential template:

```sh
./scripts/workerxy-interfaces credentials --template
```

Edit `~/.net-agent/interfaces/providers/creds.json`, filling the existing entries
you need. For example, set `OPENAI_KEY` for the models below. Do not add a second
alias for the same provider with a different value. You can rerun `credentials`
after editing to seal those values into a Vault. Template generation preserves
existing values and does not change an existing Vault source selection.

Choose models your provider account can access. Configure keys for selected
specialist/fallback models too: the bundled fallback chain includes OpenAI,
Anthropic and Groq. The model IDs are in [the model registry](config/model_registry.yaml).
Individual credential files remain supported and override matching JSON fields.
After changing credentials, restart MCP and the active frontend; a source change
requires their recreation with the saved Compose configuration. On this first
installation, continue to step 5 to start them with the new settings.

See [credential onboarding and Vault](docs/deployment/INTERFACES.md#credential-onboarding)
for paths, source selection and rotation details. Credentials stay outside the
image and source repository.

### 5. Start the CLI, or choose another interface

Run this from the **bundle directory**, not the source checkout's legacy Compose
stack. The CLI opens interactively in your terminal:

```sh
./scripts/workerxy-interfaces --cli \
  --model gpt-5.1-medium \
  --subagent-model gpt-5.1-medium \
  --automatic-context-detection \
  --association-window 5 \
  --monitor WARNING
```

Sign in as `admin` with the generated password. Try a simple prompt such as
"Explain what you can help me do." Network-device tasks additionally require
device credentials and network reachability.

Alternatively, choose **one** of these modes:

| Mode | Command | How you use it |
| --- | --- | --- |
| Enhanced TUI | `./scripts/workerxy-interfaces --tui --model gpt-5.1-medium --subagent-model gpt-5.1-medium` | Interactive agent cockpit in your terminal |
| Streamlit | `./scripts/workerxy-interfaces --streamlit` | Open `http://<docker-host>:8501` in your browser |
| Headless | `./scripts/workerxy-interfaces --headless --agent net-agent --model gpt-5.1-medium` | Foreground RabbitMQ job worker; no chat UI |

CLI/TUI/headless options follow their mode flag and are forwarded to the SDK.
For the full option list, use `./scripts/workerxy-interfaces --cli --help` (or
`--tui --help`, `--headless --help`). Headless retains unattended job execution;
run it when you intend to process jobs rather than start an interactive session.

Streamlit runs in the background. Open `http://<docker-host>:8501` using the
Docker host's IP address or DNS name, or `http://localhost:8501` on the host.
Sign in and click **Open Voice Interface** to open the same host on port 8765.
The link includes your session token. Keep it private. The embedded voice server
starts after the agent initializes.

Docker publishes both ports on all host interfaces by default. Use direct HTTP
only on trusted networks. For local-only access, set both `STREAMLIT_PORT=127.0.0.1:8501`
and `VOICE_PORT=127.0.0.1:8765` in `~/.net-agent/interfaces/compose.env` and rerun
`./scripts/workerxy-interfaces streamlit`.

Browsers require HTTPS or localhost for microphone and screen access. For those
features on a remote HTTP installation, forward both ports from your workstation.

```sh
ssh -N -L 8501:127.0.0.1:8501 -L 8765:127.0.0.1:8765 user@host
```

Then open `http://127.0.0.1:8501` locally. Keep the tunnel open while using it.

### 6. Check, switch or stop

```sh
./scripts/workerxy-interfaces status
./scripts/workerxy-interfaces logs
```

One frontend owns each installation's data root. Exit the CLI/TUI before starting
another mode; Ctrl+C stops a foreground headless worker. To switch away from
Streamlit, stop **only Streamlit**, keeping MCP and RabbitMQ running:

```sh
docker compose --env-file "$HOME/.net-agent/interfaces/compose.env" \
  -f compose.interfaces.yaml stop streamlit
./scripts/workerxy-interfaces --tui --model gpt-5.1-medium
```

For a complete shutdown:

```sh
./scripts/workerxy-interfaces down
```

This preserves application state, credentials and the broker's named volume.
The same configure/initialize setup is not needed on every launch. After a
shutdown, run your chosen mode again from the bundle directory.

### Where your data lives

| Host location | Purpose |
| --- | --- |
| `~/.net-agent/interfaces/home/` | Container home (`/data/home`): application databases, histories, memories, skills and other SDK state |
| `~/.net-agent/interfaces/providers/` | Provider credentials, mounted read-only into frontends and MCP |
| `~/.net-agent/interfaces/control/` | Persistent voice and broker connection keys |
| `~/.net-agent/interfaces/broker/` | Private RabbitMQ configuration |
| `~/.net-agent/interfaces/compose.env` | Installation paths, image digest and non-secret settings |
| Docker named volume `broker-data` (project-prefixed) | RabbitMQ queue data |

These stores remain outside the image. Back up application state and the broker
consistently. For custom data roots/projects, Vault, background headless operation
and recovery details, see the [standalone interface guide](docs/deployment/INTERFACES.md).

### Optional VPN and other installation methods

VPN is a separate optional deployment; the standalone interface Compose file does
not start a gateway. Follow the [VPN guide](documentation/vpn_gateway.md) for
gateway administration and routing to protected networks. Both the application
and the MCP executor must have the required network reachability.

The root `Dockerfile` and `docker-compose.yml` remain **legacy source-development
workflows**. They are separate from the pinned bundle above. Use
`compose.interfaces.yaml` and its launcher for the packaged CLI/TUI/Streamlit/
headless installation.

For source development without the packaged containers, use a Python 3.12+
virtual environment and install the UI extras you need:

```sh
git clone https://github.com/nkxy007/workerxy.git
cd workerxy
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[tui,streamlit]'
workerxy init
```

Source launches need their own MCP/system dependencies and RabbitMQ when using
headless/messaging features. The [source activation commands](#source-installation-commands)
below apply to that environment, not the Docker bundle.

---

## 🌟 Core Features

### 🤖 Intelligent Agent Core
2. **Agent-to-Agent (A2A)**: Dynamically attach specialist agents at runtime via `/agents`.
3. **A2A v1.0 Compliant Server**: Launch a full HTTP+JSON/REST server in headless mode to serve other agents as a service provider.
4. **Third-Party Plugins**: Define custom subagents declaratively in JSON files for runtime extensibility. ([Plugin Guide](documentation/PLUGINS.md))
5. **Streaming TUI**: Real-time token-streaming cockpit with rich formatting. ([Enhanced TUI Guide](net_deepagent_cli/tui/README.md))
6. **Security Guardrails**: Mandatory approval for sensitive ops like shell/code execution.
7. **Tool Announcements**: Real-time console feedback with human-readable descriptions for every tool call.

### 🧠 Persistent Memory & Skills
*   **Long-term Memory**: Remembers past interactions across sessions.
*   **Dynamic Skills**: Extract new capabilities from documentation instantly via `/skills add <path>`.
*   **Auto-Learning**: Updates skills based on session context.

### ⚙️ Automata (Autonomous Ops)
*   **Agent-Driven Scheduling**: The `automata_agent` subagent can programmatically schedule recurring tasks like "verify server status every 15 mins".
*   **Autonomous Execution**: WorkerXY handles the execution and logging even while you're offline.
*   **Full Lifecycle & Verification**: List, pause, resume, and inspect detailed execution logs via `/automata` or directly through the agent.

### 🛡️ Smart Middlewares
*   **NetPII Pseudonymization**: Automatically masks IPs, MACs, and URLs for privacy.
*   **Context Pruning**: Intelligent summarization as you approach token limits (85% threshold).
*   **Input Protection**: Integrated guardrails to prevent prompt injections.
*   **Tool Call Monitor**: Intercepts tool calls and evaluates them for safety using a judgement LLM. The default `legacy` mode preserves chat-based approval for Streamlit, CLI, and TUI. API consumers can explicitly select `structured` mode to pause the exact LangGraph checkpoint and resume it with a versioned, call-bound approve/deny decision; monitor failures fail closed in this mode.

### 🎙️ Live Voice Assistant
*   **Real-time Audio**: Bidirectional voice interface powered by Gemini Live.
*   **Screen Sharing**: Real-time video frame streaming via WebSocket to allow the agent to visually inspect your screen.
*   **Two-Agent Handoff**: The voice assistant takes your request, asks clarifying questions, and seamlessly hands the task off to the Networking DeepAgent for execution.
*   **Voice Readback**: Hears the final execution results naturally spoken back to you.

### 📊 Monitorability & Auditing
*   **Accuracy Calibration**: Tasks with < 50% confidence or failed executions are automatically flagged for manual review in the Review Queue.
*   **Efficiency Tracking**: Captures the duration, tool iterations, and granular JSON tool payloads (with exact arguments) to analyze efficiency loops over time.
*   **Interactive Dashboards**: Comprehensive Streamlit data tables, plots, and metrics to continuously audit the agent's accuracy and efficiency metrics natively in the UI.

### 🌐 Supported AI Providers
WorkerXY integrates with the industry's leading language model providers:
*   **OpenAI**: GPT-4o, GPT-5.1, GPT-5.4 series
*   **Anthropic**: Claude 3.5, 4.5 Sonnet
*   **Google Gemini**: Gemini 3 and 3.1 Pro/Flash
*   **DeepSeek**: DeepSeek v4 Pro, Flash (with Reasoning Support)
*   **xAI**: Grok series
*   **Groq**: Blazing fast open-source inference

---

## 🎨 User Interfaces

### 🏎️ Agent Cockpit (CLI)
A high-performance terminal UI designed for operational awareness.
- **Unified View**: Chat history, live tool execution, and logs in one place.
- **Autocomplete**: Full tab-autocompletion for all Slash-commands.

### 🌐 WorkerXY Dashboard (Streamlit)
- **Visual Logs**: Watch tool execution and agent thoughts in real-time.
- **Hot-Configuration**: Reload middlewares and settings without restarting.
- **Scoped Prompt API**: Service callers may pass per-request subagent prompt
  overrides. WorkerXY applies them only to isolated agent-definition copies;
  bundled prompts and third-party `agent.json` files remain unchanged. Existing
  callers that omit the optional mapping retain the original behavior.
- **Voice Mode**: Integrated real-time microphone support.
  > **Note for Chrome users accessing remotely via IP**: Chrome blocks microphone access on insecure origins (HTTP). To fix this, navigate to `chrome://flags/#unsafely-treat-insecure-origin-as-secure`, add your server's `http://IP:PORT`, enable the flag, and relaunch Chrome. 
  Note: these flags are not needed if you are running the agent locally and it is using loopback as your destination IP address.

---

## 🔧 Deep Tool Integrations

WorkerXY leverages the **Model Context Protocol (MCP)** to interact with your stack:

- **🌐 Browsing**: Real-time research and documentation extraction.
- **💻 Infrastructure**: SSH & CLI interaction with Cisco, Juniper, Arista, and Linux.
- **📋 ITSM**: Full **ServiceNow** integration for Incidents, Changes, and CMDB.
- **📐 NetDesign**: Automated **Draw.io** diagram generation from natural language.
- **☁️ Cloud**: Native operators for AWS, Azure, and GCP.

---

## ⌨️ Essential Slash Commands

| Command | Description |
| :--- | :--- |
| `/bootup` | Trigger a startup briefing and check for automated tasks. |
| `/session new` | Save current session and start a fresh one. |
| `/agents list` | Manage specialist A2A agents. |
| `/skills list` | View and add capabilities to the agent. |
| `/automata` | List, add, or stop background tasks. |
| `/middlewares` | Configure PII masking and context pruning. |
| `/memory` | View the agent's current persistent knowledge. |

---

## 📖 Usage Examples

### 🎮 Powered-Up Interactive CLI
Run the agent with intelligent context detection and a specific model configuration:
```bash
workerxy cli --model gpt-5.1-medium --subagent-model gpt-5.1-no-thinking --automatic-context-detection --association-window 5

workerxy cli  --model gpt-5.1-medium --subagent-model gpt-5.1-medium --automatic-context-detection --association-window 50 --monitor INFO

workerxy cli --model gpt-5.1-medium --subagent-model proxied-gpt-5.1-medium --automatic-context-detection --association-window 50 --monitor WARNING --llm-proxy-base-url https://10.10.10.1/api/v1 --llm-proxy-no-verify
```

### 🤖 Custom Headless Worker (RabbitMQ + A2A Server)
Standard headless execution processing jobs from RabbitMQ, while simultaneously serving other agents via the A2A v1.0 protocol:
```bash
workerxy headless --model gpt-5.1-medium --a2a --a2a-port 5001
```
- `--a2a`: Enables the A2A v1.0 compliant HTTP+JSON/REST server.
- `--a2a-port`: Sets the server port (default: 5001).
- SQLite persistence at `~/.net-deepagent/db/a2a_tasks.db`.

### 🔇 Independent Logging
Control screen and file logging levels independently. Use the custom `NOTICE` level for a perfect balance of visibility:
```bash
# Verbose file logging (DEBUG) but cleaner screen (NOTICE)
workerxy cli --log-level DEBUG --monitor NOTICE
```
- `--log-level`: Sets the level for the file log (`~/.net-deepagent/logs/main.log`).
- `--monitor`: Sets the level for the screen/console output only.
- Available levels: `DEBUG`, `INFO`, `NOTICE` (25), `WARNING`, `ERROR`, `CRITICAL`.

---

## 🔐 Credential Security & Vault

WorkerXY supports advanced credential management to keep your API keys secure. You can use either a **Local Encrypted Vault** or a **HashiCorp Vault** instance.

- **Local Vault**: Encrypts `creds.json` into `~/.creds.vault` with a password.
- **HashiCorp Vault**: Syncs credentials from a centralized KVv2 store.

For full setup instructions, see the [Vault Setup Guide](documentation/VAULT_SETUP.md).

## 🔀 LLM Proxy / Gateway Support

## 🧭 Optional OpenAI Decisions router analyzer

The existing dynamic router supports an explicit third analyzer strategy without
changing its default behavior:

```bash
workerxy --router-enabled --analyzer-strategy openai_decisions
```

`existing_heuristic` remains the default, while the older
`--intelligent-analyzer` flag still selects `existing_llm`. The Decisions path
uses the server-side OpenAI credential loader, sends the bounded/redacted
original operator request to `POST /v1/decisions` exactly once per turn,
validates the frozen typed response, and passes the resulting capability
requirements to WorkerXY's local routing policy. Later model, subagent, and tool
iterations reuse that validated result locally; tool and model output cannot
become Decisions input. Decisions does not select the final model. Timeouts,
refusals, malformed responses, and low confidence fall back exactly once to the
configured existing analyzer.

Three consecutive timeout, rate-limit, transport, credential, or provider
availability failures open a process-wide 30-second circuit before another
probe is permitted. Validation and low-confidence fallback do not open the
availability circuit.

Multi-user callers need `cap_router_openai_decisions`; administrators retain
access. The Streamlit router panel exposes the same mutually exclusive strategy
selector. Use `--decisions-fallback-strategy existing_llm` only when the extra
fallback model call is acceptable.

Each routed turn persists a bounded `OpenAI Decisions routing` span in the
normal execution trace, regardless of whether history-feedback tuning is
enabled. The span records `accepted` or `fallback`, bounded latency and usage,
the fallback category, and WorkerXY's final selected model. It deliberately
excludes the operator prompt and raw Decisions response. This applies to the
service/UI path and CLI/TUI traces without changing their existing launch or
model-tracking interfaces.

WorkerXY supports routing models through generic LLM gateways (like Portkey or LiteLLM) using the `proxied-` model prefix.

**Required Credentials (`~/.net-deepagent/creds.json` or Vault):**
- `LLM_PROXY_API_KEY`: Your proxy's API key.
- `LLM_PROXY_BASE_URL`: Your proxy's base URL (e.g., `https://api.portkey.ai/v1`).

**Usage in CLI:**
```bash
workerxy cli --model proxied-gpt-4o --llm-proxy-base-url https://api.portkey.ai/v1
```
*(Optionally use `--llm-proxy-no-verify` if your proxy uses self-signed certificates, such as Portkey in an air-gapped network).*

**Usage in UI:**
Open the **Model Selection** sidebar, fill in the **Proxy Model Name** (e.g., `gpt-4o`) and **Proxy Base URL**, and the agent will automatically re-initialize.

## Source installation commands

The following commands apply to a manual/source installation. Packaged Docker
users should use `scripts/workerxy-interfaces` as shown in the quick start.

| Command | Component | Description |
| :--- | :--- | :--- |
| `workerxy start-cli` | **Smart CLI** | Multi-tool: Starts MCPs + launches Interactive TUI. |
| `workerxy start-headless` | **Smart Worker** | Multi-tool: Starts MCPs & Discord + launches Headless worker. |
| `workerxy start-gui` | **Smart Dashboard** | Multi-tool: Starts MCPs + launches Streamlit UI. |
| `workerxy start-all` | **Full Stack** | Multi-tool: Starts MCPs, Discord, Headless, and UI in one go. |
| `workerxy mcp base` | **Core MCP** | Launch the primary network/ITSM tool server (Port 8000). |
| `workerxy mcp lab` | **Lab MCP** | Launch the EVE-NG/Lab automation server (Port 8001). |
| `workerxy cli` | **Direct CLI** | Launch the TUI directly (requires background MCPs). |
| `workerxy ui` | **Direct UI** | Launch Streamlit directly (requires background MCPs). |
| `workerxy skill` | **Skill Manager** | CLI tool for creating and managing agent capabilities. |
| `workerxy init` | **Setup Wizard** | Interactive tool for configuring credentials and skills. |

Extra examples:
 `workerxy cli --model gpt-5.1-medium --subagent-model gpt-5.1-no-thinking --automatic-context-detection --association-window 5`

 `workerxy headless --model gpt-5.1-medium --subagent-model gpt-5.1-no-thinking`

 `streamlit run ui/app.py --logger.level=debug`

---

Built with ❤️ by the XTOFTech Advanced Agentic Coding team.
