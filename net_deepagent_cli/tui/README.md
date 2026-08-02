# 🖥️ WorkerXY Enhanced TUI (Textual Cockpit)

The **Enhanced TUI** is a modern, terminal-native 4-pane operational cockpit for WorkerXY built with [Textual](https://textual.textualize.io/). It provides real-time streaming, interactive agent execution graph visualization, background task management, session history persistence, and security approval gates directly in your terminal.

---

## 🚀 Quickstart & How to Run

Launch WorkerXY in **Enhanced TUI** mode by adding the `--tui-enhanced` flag when starting the CLI:

```bash
# Launch with default model configuration
python -m net_deepagent_cli.cli --tui-enhanced

# Launch with specific main model and analyzer
python -m net_deepagent_cli.cli --tui-enhanced --main-model gpt-4o

# Run standalone entrypoint directly
python -m net_deepagent_cli.entrypoint --tui-enhanced
```

---

## 📐 4-Pane Dashboard Layout

The cockpit is organized into 4 distinct operational panels:

```
┌─────────────────────────────────────────────────────────────────────────────┐
│ STATUS BAR: Agent State │ Active Tasks │ Total Nodes │ Errors │ Sessions    │
├──────────────────────────────────────────┬──────────────────────────────────┤
│                                          │ [3] TASKS PANEL                  │
│ [1] CONVERSATION PANEL                   │ Data table tracking active/done  │
│ Real-time streaming assistant dialogue,  │ sub-tasks & background jobs.     │
│ user prompts, system events, & dividers  ├──────────────────────────────────┤
│                                          │ [2] LIVE AGENT GRAPH             │
│                                          │ Real-time tree view of agent     │
│                                          │ iterations & subagent execution. │
├──────────────────────────────────────────┴──────────────────────────────────┤
│ [>] COMMAND INPUT: Type a message or slash command…                         │
├─────────────────────────────────────────────────────────────────────────────┤
│ FOOTER BAR: Hotkeys & Navigation Summary                                    │
└─────────────────────────────────────────────────────────────────────────────┘
```

1. **Conversation Panel (Pane 1)**: Renders streaming chat logs, prompt-response history, system notices, and session transition dividers.
2. **Live Agent Graph (Pane 2)**: Displays an append-only tree representation of subagents, LLM calls (`ChatOpenAI`), and tool invocations as they execute in real time.
3. **Tasks Panel (Pane 3)**: Tracks running and historical tasks with step counts, active subagent counts, and execution status.
4. **Command Input**: Quick entry bar for natural language prompts and slash `/` commands.

---

## ⌨️ Keybindings & Navigation

### Global Focus Hotkeys
| Key | Action |
| :--- | :--- |
| `1` | Focus **Conversation Panel** (enables scroll inspection) |
| `2` | Focus **Live Agent Graph** (enables single-step node selection) |
| `3` | Focus **Tasks Panel** (enables row selection & inspection) |
| `4` | Focus **Log Panel** |
| `Esc` | Return focus to **Command Input** from any pane |
| `Ctrl+P` | Open **Command Palette** modal (fuzzy search) |
| `Tab` / `Shift+Tab` | Cycle focus sequentially through panels |
| `j` / `k` | Navigate focus between panels |
| `?` | Show interactive keyboard help notification |
| `q` / `Ctrl+C` | Quit WorkerXY TUI |

---

### In-Pane Navigation Controls

#### Live Agent Graph (`Focus: 2`)
- `Up` / `Down` Arrow keys: Select individual execution nodes step-by-step.
- `g` / `G`: Jump to the first / last node in the call graph.
- `Enter`: Open the **Node Inspector** modal for the selected node (views exact inputs, outputs, model metadata, tokens, and execution duration).

#### Tasks Panel (`Focus: 3`)
- `Up` / `Down` Arrow keys: Navigate through task rows.
- `Enter`: Open the **Task Inspector** modal for granular task state.

---

## ⚡ Slash Commands & Command Palette

You can trigger the **Command Palette** overlay at any time by pressing **`Ctrl+P`** or by simply typing **`/`** in the command input bar. 

### Available Slash Commands

#### Session Management
| Command | Description |
| :--- | :--- |
| `/session new` or `/new` | Reset current session and start a new workspace session |
| `/session save <name>` or `/save <name>` | Save current message history and context to disk |
| `/session resume [name]` or `/resume [name]` | Resume a saved session (opens session browser if name omitted) |
| `/sessions` | Open the **Session List Modal** to browse, load, or delete saved sessions |

#### Panel Shortcuts
| Command | Description |
| :--- | :--- |
| `/graph` | Jump focus directly to the Live Agent Graph |
| `/tasks` | Jump focus directly to the Tasks Panel |
| `/logs` | Jump focus directly to the Log Panel |
| `/logs filter <keyword>` | Filter logs by keyword |

#### Agent & Subagent Operations
| Command | Description |
| :--- | :--- |
| `/skills list` | List available dynamic skills |
| `/skills add <path>` | Create a new skill from a document or reference file |
| `/skills update` | Update an existing skill from context |
| `/agents list` | List registered Agent-to-Agent (A2A) subagents |
| `/agents add` | Dynamically attach a new A2A subagent |
| `/automata list` | List running autonomous background schedules |
| `/automata add` | Add a new autonomous task schedule |
| `/automata stop <id>` | Stop an autonomous task schedule by ID |
| `/memory` | Show current agent memory footprint |
| `/middlewares` | Manage custom execution middlewares |
| `/models` | List connected LLMs |
| `/config` | Open configuration settings |
| `/help` | Show available commands |
| `/quit` or `/exit` | Exit the application |

---

## 🛠️ Key Features & Capabilities

### 1. Interactive Node Inspector
Pressing `Enter` on any selected node in the Live Agent Graph opens a modal detailing:
- **Metadata**: Node ID, Parent ID, Kind (`agent_call` / `tool_call`), Status, Model (`gpt-4o`, `ChatOpenAI`), Agent Type (`network_agent`, `automata_agent`), Start Time, Duration, and Token consumption (`prompt + completion`).
- **Input Payload**: The exact prompt or tool arguments supplied to the model/tool.
- **Output Payload**: The raw output generated by the LLM or tool.

### 2. Auto-Triggering Command Palette
Typing `/` in the command input automatically opens the Command Palette overlay. Selecting any command with arguments (e.g. `/save`) gracefully populates the input bar with the command string and places the cursor at the end so you can append parameters before submitting.

### 3. Session Persistence & Continuity
Sessions are saved as serialized message arrays (using LangChain message formats) in `.sessions/`. When a session is loaded or reset, the Conversation Panel inserts visual session transition dividers while keeping the full execution trace accessible.

### 4. Interactive Security Approval Gate
When sensitive actions (e.g., executing bash commands or modifying critical configs) require user consent, an **Approval Gate Modal** automatically pops up over the cockpit, presenting details of the action and providing `[Approve]`, `[Deny]`, and `[Edit]` buttons.

---

## 🔧 Troubleshooting & Customization

- **Recursion Limit**: Large diagnostic tasks involving multi-step tool loops have their LangGraph recursion limit set to `250` steps to prevent early termination.
- **Theme Customization**: TUI colors and panel borders are controlled by `net_deepagent_cli/tui/themes/default.tcss`.
