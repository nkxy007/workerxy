# 🤖 WorkerXY

**The Ultimate AI Copilot for Network Operations & Automation.**

WorkerXY is a high-performance, agentic AI system designed to streamline network diagnostics, cloud management, and datacenter operations. From troubleshooting network and systems drifts to managing global AWS clusters, WorkerXY is your specialist operational companion.

<div align="center">

![WorkerXY Dashboard](screenshots/workerxy_page.png)

</div>

---

## 🌟 Core Features

### 🤖 Intelligent Agent Core
2. **Agent-to-Agent (A2A)**: Dynamically attach specialist agents at runtime via `/agents`.
3. **A2A v1.0 Compliant Server**: Launch a full HTTP+JSON/REST server in headless mode to serve other agents as a service provider.
4. **Third-Party Plugins**: Define custom subagents declaratively in JSON files for runtime extensibility. ([Plugin Guide](file:///workerxy/documentation/PLUGINS.md))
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

## ⚙️ Quick Start

### 📋 Prerequisites
- Python 3.12+
- `uv` (recommended) or `pip`
- RabbitMQ (required for Discord/Headless modes)

### 🐳 Docker Installation (Recommended)
The easiest way to get started with all system dependencies (like RabbitMQ and browsers):

```bash
# Clone and enter
git clone https://github.com/nkxy007/workerxy.git
cd workerxy

# (Linux only) Ensure your user has Docker permissions
sudo usermod -aG docker $USER && newgrp docker

# Build the unified image
docker compose build

# Option 0: Initialize credentials & skills (First time only)
docker compose run --rm init

# Option 1: Start everything (MCPs, Headless, Discord, UI) in one container
docker compose up all

# Option 2: Run the smart CLI (Interactive Terminal with dual MCPs running in background)
docker compose run --rm cli

# Option 3: Start the smart Headless Worker (Headless loop + dual MCPs + Discord Bot)
docker compose up headless

# Option 4: Start the smart GUI (Streamlit Web UI + dual MCPs)
docker compose up gui
```

### 🔐 VPN-enabled deployment

WorkerXY can run behind the composable StrongSwan IKEv2 gateway when it needs
access to a protected remote network. This deployment is separate from the
standard Compose stack and does not require UI configuration.

See the [VPN Gateway Guide](documentation/vpn_gateway.md) for the architecture,
peer settings, secret setup, startup commands, status checks, and instructions
for attaching additional services to the gateway. The included strongMan
management interface is published at `http://<docker-host>:1515` by default.

### 🌍 Run From Anywhere (Global Alias)
To avoid having to `cd` into the `workerxy` directory every time, simply create a global alias in your shell configuration (e.g., `~/.bashrc` or `~/.zshrc`):

```bash
# Add this line to your ~/.bashrc or ~/.zshrc
alias workerxy-docker='docker compose -f /path/to/your/cloned/workerxy/docker-compose.yml --project-directory /path/to/your/cloned/workerxy'

# Reload your shell
source ~/.bashrc

# Now you can start the UI from anywhere:
workerxy-docker up gui
```

### 🛠 Manual Installation
```bash
# Clone and enter
git clone https://github.com/nkxy007/workerxy.git
cd workerxy

# Install dependencies
pip install -e .

# Run the initialization script
workerxy init
```

## 🔐 Credential Security & Vault

WorkerXY supports advanced credential management to keep your API keys secure. You can use either a **Local Encrypted Vault** or a **HashiCorp Vault** instance.

- **Local Vault**: Encrypts `creds.json` into `~/.creds.vault` with a password.
- **HashiCorp Vault**: Syncs credentials from a centralized KVv2 store.

For full setup instructions, see the [Vault Setup Guide](file:///home/<user>/workspace/workerxy/documentation/VAULT_SETUP.md).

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

## 🚀 Activation Matrix

After installation and initialization, start your components using the `workerxy` multi-tool CLI.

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

 `docker compose run --rm cli --model gpt-5.1-medium --subagent-model gpt-5.1-no-thinking --automatic-context-detection --association-window 5 --log-level WARNING`

 `streamlit run ui/app.py --logger.level=debug`

---

Built with ❤️ by the XTOFTech Advanced Agentic Coding team.
