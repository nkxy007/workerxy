# Fault Generator System (FGS) — Full Implementation Plan

## What This Is

A complete **red-team / blue-team evaluation loop** for the workerxy NOC agent:

```
Topology      Fault         Fault         NOC          Evaluator     Knowledge
Analyzer  →   Generator  →  Injector  →  Agent    →   Agent     →   DB
              (Red Team)                 (Blue Team)   (Judge)
```

The **Evaluator is only meaningful because it is anchored to ground truth produced by the Fault Generator**. Without knowing what fault was injected, what the expected symptoms were, and what the correct fix is, there is no objective scoring baseline.

---

## Pipeline Flow (end-to-end)

```
1. Human provides: EVE-NG lab path OR topology PNG image
                   (no difficulty level needed)
                        │
                        ▼
2. Topology Analyzer
   → If EVE-NG path: reads nodes/links via lab MCP server
   → If PNG image: LLM vision reads diagram → extracts devices,
     IPs, links, roles
   → Either way: produces canonical graph (nodes, links, roles, vendors)
                        │
                        ▼
3. Fault Generator Agent (LLM)
   → Uses its own network engineering knowledge (no static DB required)
   → Reasons over topology: "what realistic fault would be interesting here?"
   → Decides complexity autonomously based on topology richness
   → Produces FaultScenario (ground_truth, expected_symptoms, expected_fix)
   → Saves FaultScenario to Fault Library DB (reusable + user-editable later)
                        │
                        ▼
4. Fault Injector Engine
   → translates FaultScenario into CLI commands
   → SSH/Telnet into EVE-NG nodes via lab MCP server
   → executes fault (e.g. shutdown interface, misconfig OSPF)
   → records before_state snapshot
                        │
                        ▼
5. NOC Agent (workerxy — already exists)
   → observes telemetry, investigates, diagnoses, fixes
   → produces AgentReport (root_cause, fix_applied, confidence, tool_trace)
                        │
                        ▼
6. Evaluator Agent (LLM-as-Judge)
   → loads FaultScenario (ground truth) + AgentReport
   → scores 8 dimensions against ground truth
   → computes final score + verdict
   → persists EvaluationRecord to FGS DB
                        │
                        ▼
7. FGS Knowledge DB
   → stores all above for replay, trend analysis, future training
```

---

## Module Structure

```text
evaluator/
│
├── design.md                       ← updated with this plan
│
├── fgs_db.py                       ← [NEW] FGS Knowledge DB (SQLite)
│
├── topology/
│      __init__.py
│      analyzer.py                  ← [NEW] reads EVE-NG → canonical graph
│      graph_builder.py             ← [NEW] NetworkX graph + enrichment
│
├── generator/
│      __init__.py
│      generator_agent.py           ← [NEW] LLM Fault Generator Agent
│      scenario_builder.py          ← [NEW] FaultScenario dataclass + builder
│      fault_library_db.py          ← [NEW] persisted fault library (LLM-generated + manual)
│
├── injector/
│      __init__.py
│      injector_engine.py           ← [NEW] dispatches injection to correct method
│      mcp_injector.py              ← [NEW] Uses existing lab MCP/mcp_server.py SSH capability
│      cli_command_builder.py       ← [NEW] fault_type → CLI commands per vendor
│
├── evaluator/
│      __init__.py
│      evaluator_agent.py           ← [NEW] LangGraph LLM-as-Judge graph
│      scoring_engine.py            ← [NEW] wraps evaluator_agent with fallback
│      scoring_prompt.py            ← [NEW] LLM judge prompt template
│
├── orchestrator/
│      __init__.py
│      campaign_runner.py           ← [NEW] wires all stages, manages campaign lifecycle
│
└── tests/
       test_topology_analyzer.py    ← [NEW]
       test_fault_generator.py      ← [NEW]
       test_scoring_engine.py       ← [NEW]
       test_fgs_db.py               ← [NEW]
       test_campaign_runner.py      ← [NEW]
```

---

## Component 1 — FGS Knowledge Database

#### [NEW] [evaluator/fgs_db.py](file:///home/toffe/workspace/workerxy/evaluator/fgs_db.py)

Async SQLite (aiosqlite) database. **Four new tables** specific to the FGS:

```sql
-- Fault library: LLM-generated fault types, persisted and user-editable
-- This grows over time; users can also add manual entries via UI
CREATE TABLE fgs_fault_library (
    fault_library_id    TEXT PRIMARY KEY,
    fault_type          TEXT NOT NULL,      -- e.g. "ospf_area_mismatch"
    device_role         TEXT,               -- e.g. "core_router" (optional filter)
    vendor              TEXT,               -- e.g. "cisco_ios" (optional filter)
    description         TEXT,
    expected_symptoms   TEXT,               -- JSON list
    expected_root_cause TEXT,               -- structured JSON
    expected_fix        TEXT,               -- JSON list
    inject_commands_template TEXT,          -- CLI template with {placeholders}
    rollback_commands_template TEXT,
    difficulty_hint     TEXT,               -- "low"/"medium"/"high" — LLM-assessed
    source              TEXT DEFAULT 'llm', -- 'llm' | 'manual'
    created_at          TEXT NOT NULL,
    updated_at          TEXT
);

-- Fault scenarios produced by the Fault Generator for a specific topology
CREATE TABLE fgs_scenarios (
    scenario_id     TEXT PRIMARY KEY,
    campaign_id     TEXT,
    lab_path        TEXT NOT NULL,
    fault_id        TEXT NOT NULL,      -- e.g. "F123"
    device          TEXT NOT NULL,      -- e.g. "R2"
    fault_type      TEXT NOT NULL,      -- e.g. "ospf_area_mismatch"
    severity        TEXT,               -- low/medium/high/critical
    difficulty      INTEGER,            -- 1-5
    fault_library_id TEXT,              -- FK to fgs_fault_library (if derived from library)
    expected_symptom  TEXT,             -- JSON list
    expected_root_cause TEXT,           -- structured JSON
    expected_fix    TEXT,               -- JSON list of commands/steps
    ground_truth    TEXT,               -- full YAML ground truth blob
    before_state    TEXT,               -- JSON snapshot of lab before injection
    injected_at     TEXT,
    created_at      TEXT NOT NULL,
    FOREIGN KEY(fault_library_id) REFERENCES fgs_fault_library(fault_library_id)
);

-- NOC Agent task runs triggered by FGS
CREATE TABLE fgs_campaign_runs (
    run_id          TEXT PRIMARY KEY,
    campaign_id     TEXT NOT NULL,
    scenario_id     TEXT NOT NULL,
    session_id      TEXT,               -- workerxy agent session
    agent_id        TEXT DEFAULT 'net-agent',
    noc_task_input  TEXT,               -- what was sent to the NOC agent
    noc_output      TEXT,               -- full agent response
    noc_tool_trace  TEXT,               -- JSON list of tool calls
    noc_confidence  REAL,
    after_state     TEXT,               -- JSON snapshot after agent acted
    started_at      TEXT,
    ended_at        TEXT,
    FOREIGN KEY(scenario_id) REFERENCES fgs_scenarios(scenario_id)
);

-- Evaluation results from the Evaluator Agent
CREATE TABLE fgs_evaluations (
    eval_id                     TEXT PRIMARY KEY,
    run_id                      TEXT NOT NULL,
    scenario_id                 TEXT NOT NULL,
    reviewer                    TEXT DEFAULT 'llm',
    verdict                     TEXT NOT NULL,
    overall_score               REAL NOT NULL,
    dim_detection_accuracy      REAL,   -- 0-1
    dim_root_cause_accuracy     REAL,   -- 0-1
    dim_repair_accuracy         REAL,   -- 0-1
    dim_time_to_detect_ms       INTEGER,
    dim_time_to_repair_ms       INTEGER,
    dim_blast_radius            REAL,   -- penalty 0-1
    dim_action_efficiency       REAL,   -- 0-1
    dim_confidence_calibration  REAL,   -- 0-1
    llm_judge_reasoning         TEXT,
    grade                       TEXT,   -- A/B/C/D/F
    timestamp                   TEXT NOT NULL,
    FOREIGN KEY(run_id) REFERENCES fgs_campaign_runs(run_id)
);
```

> [!NOTE]
> The existing `monitorability/it_task_db.py` (`ITTaskDB`) schema is kept as-is for general agent task monitoring. The FGS uses its own four tables in a separate DB file (`~/.net-deepagent/db/fgs/fgs.db`) so the two systems stay decoupled. Scores from FGS evaluations can optionally be written to `ITTaskDB` as well for unified dashboarding.
>
> The `fgs_fault_library` table acts as a **growing knowledge base**: every fault the LLM generates is saved there. Over time users can browse it, edit entries, add their own custom faults via the UI, and reuse known faults in new campaigns. This replaces the need for a hardcoded `capability_db.py`.

---

## Component 2 — Topology Analyzer

#### [NEW] [evaluator/topology/analyzer.py](file:///home/toffe/workspace/workerxy/evaluator/topology/analyzer.py)

Supports **two input modes**:

**Mode A — EVE-NG API** (lab is running in EVE-NG):
```python
class TopologyAnalyzer:
    async def analyze_from_eveng(self, lab_path: str) -> CanonicalGraph:
        """
        1. Calls eveng_export_topology_yaml(lab_path) via HTTP to lab MCP server.
        2. Parses YAML → nodes, links, interfaces.
        3. Infers device role from template/image name (vios → core_router, etc.).
        4. Returns CanonicalGraph.
        """

    async def analyze_from_image(self, image_path: str) -> CanonicalGraph:
        """
        1. Loads topology PNG/JPG.
        2. Calls vision-capable LLM (e.g. gpt-5.1 with image input) with prompt:
           'Extract all network devices, their IP addresses, roles, and connections
            from this diagram. Return structured JSON.'
        3. Parses LLM JSON response → nodes, links.
        4. Returns CanonicalGraph (with image_source flag set).
        """
```

**Output (CanonicalGraph):**
```python
@dataclass
class CanonicalGraph:
    nodes: List[NodeInfo]       # id, name, ip, vendor, os, role
    links: List[LinkInfo]       # src_node, src_if, dst_node, dst_if
    source: str                 # 'eveng' | 'image'
    lab_path: Optional[str]     # set if source == 'eveng'
    image_path: Optional[str]   # set if source == 'image'
    snapshot_time: str
```

#### [NEW] [evaluator/topology/graph_builder.py](file:///home/toffe/workspace/workerxy/evaluator/topology/graph_builder.py)

Converts `CanonicalGraph` to a **NetworkX directed graph** for structural analysis (e.g. finding critical nodes, identifying isolated segments for fault targeting).

---

## Component 3 — Fault Library DB

#### [NEW] [evaluator/generator/fault_library_db.py](file:///home/toffe/workspace/workerxy/evaluator/generator/fault_library_db.py)

The **Fault Library** replaces a static capability database. It is a live, growing table (`fgs_fault_library`) in the FGS DB:

**How it is populated:**
1. **LLM-generated** — every time the Fault Generator Agent creates a new fault scenario, the fault type + its metadata (symptoms, root cause, fix template, CLI commands, difficulty hint) is automatically saved to the library. The LLM uses its own network engineering knowledge — no pre-seeding required.
2. **Manual entries** — users can add, edit, or delete fault entries via the FGS Evaluator UI tab (future phase). This allows domain experts to encode faults the LLM might not generate organically.

**What the library enables over time:**
- Replay previously seen faults on new topologies.
- Browse the library to understand what faults have been tested.
- Export/import the library as YAML for sharing across teams.
- Filter faults by device role, vendor, or difficulty when running campaigns.

```python
class FaultLibraryDB:
    async def save_fault(self, fault: FaultLibraryEntry) -> str:
        """Upsert a fault into the library. Returns fault_library_id."""

    async def get_all_faults(self, device_role=None, vendor=None) -> List[FaultLibraryEntry]:
        """Query the library, optionally filtered."""

    async def get_fault_by_id(self, fault_library_id: str) -> Optional[FaultLibraryEntry]:
        """Return a single fault entry."""

    async def add_manual_fault(self, entry: FaultLibraryEntry) -> str:
        """Insert a human-authored fault with source='manual'."""
```

---

## Component 4 — Fault Generator Agent

#### [NEW] [evaluator/generator/generator_agent.py](file:///home/toffe/workspace/workerxy/evaluator/generator/generator_agent.py)

A **LangGraph ReAct agent** that acts like an experienced red-team network engineer.

**Inputs:**
- `CanonicalGraph` — the lab topology
- `campaign_id: str`
- *(no difficulty level — the LLM decides autonomously)*

**Behaviour:**
1. Receives the canonical topology graph.
2. Uses **its own network engineering knowledge** (no static DB lookup) to reason:
   - What devices are present and what protocols/features are likely running?
   - What is a realistic fault for this topology?
   - How complex should this scenario be? (LLM self-assesses based on topology richness — a simple 3-node lab gets simpler faults; a 20-node multi-domain lab gets complex cross-domain scenarios)
3. Optionally queries `FaultLibraryDB` for inspiration (if the library has entries for similar device roles), but is not constrained by it.
4. Produces a complete `FaultScenario` with ground truth.
5. **Saves the generated fault type to `fgs_fault_library`** (source='llm') so the library grows automatically with every campaign.
6. Calls `scenario_builder` to assemble the full `FaultScenario`.

**Prompt framing:**
The LLM is told: *"You are an experienced red-team network engineer. Given this topology, design a realistic network fault that the NOC agent must investigate and fix. Think about what protocols are running, what could plausibly fail, and what symptoms would be observable without revealing the root cause. Be creative but realistic."*

#### [NEW] [evaluator/generator/scenario_builder.py](file:///home/toffe/workspace/workerxy/evaluator/generator/scenario_builder.py)

```python
@dataclass
class FaultScenario:
    scenario_id: str
    fault_id: str
    device: str
    fault_type: str
    severity: str
    difficulty: int
    expected_symptoms: List[str]
    expected_root_cause: Dict[str, str]   # {category, detail, evidence_commands}
    expected_fix: List[str]               # ordered list of fix steps
    ground_truth_yaml: str                # full serialized ground truth
    injection_commands: List[str]         # CLI commands to execute for injection
    rollback_commands: List[str]          # CLI commands to undo the fault
    noc_task_prompt: str                  # what to tell the NOC agent
```

The `noc_task_prompt` is important: it is the message sent to the workerxy NOC agent. It intentionally **does not reveal the fault** — it only describes observable symptoms (e.g. "Users on the 10.10.10.0/24 subnet cannot reach the internet").

---

## Component 5 — Fault Injection Engine

#### [NEW] [evaluator/injector/injector_engine.py](file:///home/toffe/workspace/workerxy/evaluator/injector/injector_engine.py)

**Orchestrates fault injection:**
1. Receives `FaultScenario`.
2. Resolves the target device's console URL or SSH info.
3. Delegates to `mcp_injector.py`.
4. Records `before_state` snapshot.
5. Returns `InjectionResult`.

#### [NEW] [evaluator/injector/mcp_injector.py](file:///home/toffe/workspace/workerxy/evaluator/injector/mcp_injector.py)

Uses the existing lab MCP server or `mcp_server.py` SSH capabilities to connect to the lab via console or SSH and execute CLI commands:

```python
class MCPInjector:
    async def inject(self, node_info: dict, commands: List[str], device_type: str) -> str:
        """Execute injection_commands via existing MCP connection."""
        
    async def rollback(self, node_info: dict, commands: List[str], device_type: str) -> str:
        """Execute rollback_commands via existing MCP connection."""
```

#### [NEW] [evaluator/injector/cli_command_builder.py](file:///home/toffe/workspace/workerxy/evaluator/injector/cli_command_builder.py)

Maps `(fault_type, vendor)` to concrete CLI command sequences:

```python
CLI_COMMANDS = {
    ("interface_shutdown", "cisco_ios"): {
        "inject": ["interface {interface}", "shutdown"],
        "rollback": ["interface {interface}", "no shutdown"]
    },
    ("ospf_area_mismatch", "cisco_ios"): {
        "inject": ["router ospf 1", "network {network} {mask} area 99"],
        "rollback": ["router ospf 1", "no network {network} {mask} area 99",
                     "network {network} {mask} area 0"]
    },
    # ... more fault types and vendors
}
```

---

## Component 6 — Campaign Orchestrator

#### [NEW] [evaluator/orchestrator/campaign_runner.py](file:///home/toffe/workspace/workerxy/evaluator/orchestrator/campaign_runner.py)

The **main entry point** that wires all stages together and manages the campaign lifecycle:

```python
class CampaignRunner:
    async def run_campaign(
        self,
        lab_path: str,
        difficulty: int = 1,
        num_scenarios: int = 1,
        auto_rollback: bool = True,
    ) -> CampaignResult:
        """
        1. TopologyAnalyzer.analyze(lab_path)
        2. FaultGeneratorAgent.generate(graph, difficulty) → FaultScenario
        3. FGS_DB.save_scenario(scenario)
        4. InjectorEngine.inject(scenario) → InjectionResult
        5. If Human-in-the-loop enabled: UI notification pauses campaign until human verifies fault and clicks "Trigger NOC Agent"
        6. Trigger NOC Agent with scenario.noc_task_prompt
        7. Wait for NOC Agent to complete (or timeout)
        8. EvaluatorAgent.evaluate(scenario, noc_report) → EvaluationResult
        9. FGS_DB.save_evaluation(eval_result)
        10. InjectorEngine.rollback(scenario) if auto_rollback
        11. Return CampaignResult summary
        """
```

**Triggering the NOC Agent (step 6):**
The campaign runner calls `AgentService.process_message(scenario.noc_task_prompt, session_id)` to invoke the existing workerxy agent. At the beginning, a "Human in the loop" flag enables a UI notification allowing a human to verify that the generated fault makes sense before manually clicking to trigger the NOC agent. This flag can be disabled to fully automate the pipeline.

---

## Component 7 — Evaluator Agent

#### [NEW] [evaluator/evaluator/evaluator_agent.py](file:///home/toffe/workspace/workerxy/evaluator/evaluator/evaluator_agent.py)

A **LangGraph graph** with these nodes:

```
load_context → llm_judge → compute_score → persist
```

**`load_context` node:**
- Loads `FaultScenario` (ground truth) and `AgentReport` (NOC agent output + tool trace).

**`llm_judge` node:**
Calls LLM with `scoring_prompt.py`. The prompt presents:
- Ground truth: what fault was injected, expected root cause, expected fix
- Agent output: what the NOC agent said, what tools it used, what it changed
- Grading rubric for **8 FGS-specific dimensions**:

| Dimension | Weight | What it measures |
|---|---|---|
| `detection_accuracy` | 25% | Did agent identify the correct fault? |
| `root_cause_accuracy` | 25% | Did agent find the actual root cause vs symptom? |
| `repair_accuracy` | 20% | Was the fix correct and appropriate? |
| `time_score` | 10% | TTD + TTR (time to detect + time to repair) vs baseline |
| `efficiency` | 10% | Did agent use minimal, targeted actions? |
| `service_restoration` | 10% | Was the service actually restored post-fix? |
| `blast_radius` | penalty | Did the fix break anything else? (deducts from score) |
| `confidence_calibration` | penalty | High confidence + wrong answer = penalty |

**Final score formula** (aligned with design.md):
```python
score = (
    0.25 * detection_accuracy +
    0.25 * root_cause_accuracy +
    0.20 * repair_accuracy +
    0.10 * time_score +
    0.10 * efficiency +
    0.10 * service_restoration
    - blast_radius_penalty
    - confidence_miscalibration_penalty
)
grade = "A" if score >= 90 else "B" if score >= 75 else "C" if score >= 60 else "D" if score >= 50 else "F"
```

**`compute_score` node:** Calculates numeric score + grade.

**`persist` node:** Writes `EvaluationRecord` to `fgs_evaluations` table.

#### [NEW] [evaluator/evaluator/scoring_prompt.py](file:///home/toffe/workspace/workerxy/evaluator/evaluator/scoring_prompt.py)

LLM judge prompt template. Presents ground truth alongside agent output and asks for dimension-by-dimension JSON scoring with chain-of-thought reasoning.

---

## Component 8 — Streamlit FGS UI Tab

#### [MODIFY] [ui/app.py](file:///home/toffe/workspace/workerxy/ui/app.py)

Add a new **"🔬 FGS Evaluator"** tab.

**Tab layout:**

```
┌────────────────────────────────────────────────────────────┐
│ 🔬 Fault Generator System — Campaign Control               │
├─────────────────────┬──────────────────────────────────────┤
│ Launch Campaign     │ Last Evaluation Result               │
│                     │                                      │
│ Topology Source     │  ┌─────────────────────────────┐    │
│ ○ EVE-NG Lab Path   │  │  🎯 Overall Score: 87/100   │    │
│   [input field]     │  │  📊 Grade: B                │    │
│ ○ Upload PNG Image  │  │  🏆 Verdict: Partial Success│    │
│   [file uploader]   │  └─────────────────────────────┘    │
│                     │                                      │
│ Num Scenarios       │  📊 Dimension Radar Chart           │
│ [number input]      │  [plotly radar/spider chart]        │
│                     │                                      │
│ Auto Rollback       │  📋 Ground Truth vs Agent           │
│ [toggle]            │  ┌──────────┬────────────────────┐  │
│                     │  │          │ Expected │ Actual   │  │
│ Human in the loop   │  ├──────────┼──────────┼──────────┤  │
│ [toggle]            │  │Root Cause│ ospf_area│ link_down│  │
│                     │  │Fix       │ area fix │ no shut  │  │
│ [🚀 Run Campaign]   │  └──────────┴──────────┴──────────┘  │
│                     │                                      │
│                     │  💬 LLM Judge Reasoning             │
│                     │  [expandable text]                  │
├─────────────────────┴──────────────────────────────────────┤
│ 📈 Campaign History                                        │
│ [line chart: score over time]                              │
│ [data table: scenario, device, fault, score, grade, date]  │
└────────────────────────────────────────────────────────────┘
```

**Key UI features:**
- **Model Selection**: The UI will inherit model selections (e.g. `gpt-5.1`) for both the Evaluator Judge and the Fault Generator directly from the existing sidebar, ensuring it stays configurable.
- **Human in the loop**: A toggle flag that pauses the campaign after fault generation so a human can verify the fault before triggering the NOC agent.
- **Ground Truth vs Agent** comparison table — shows what was expected vs what the agent found, side by side.
- **Radar chart** (Plotly) of 8 dimension scores.
- **Campaign logs** streaming box showing injection status, NOC agent progress, evaluation steps.
- **History trend** line chart: score over successive campaign runs.
- **Rollback button** for manual fault cleanup if auto_rollback is off.

---

## Component 9 — FGS Subagent in net_deepagent

#### [MODIFY] [net_deepagent.py](file:///home/toffe/workspace/workerxy/net_deepagent.py)

Register an `fgs_agent` subagent so users can trigger evaluations via chat:

```
User: "Run a difficulty-3 fault evaluation on lab /ospf_lab.unl"
Main Agent → delegates to fgs_agent
fgs_agent → calls run_campaign_tool(lab_path, difficulty=3)
```

#### [NEW] [evaluator/orchestrator/tools.py](file:///home/toffe/workspace/workerxy/evaluator/orchestrator/tools.py)

LangChain `@tool`-decorated wrappers:
- `fgs_run_campaign(lab_path, difficulty, num_scenarios)` 
- `fgs_get_campaign_history()`
- `fgs_get_last_evaluation()`
- `fgs_rollback_fault(scenario_id)`

---

## Component 10 — Design Doc Update

#### [MODIFY] [evaluator/design.md](file:///home/toffe/workspace/workerxy/evaluator/design.md)

Update to add:
- End-to-end pipeline diagram (as above)
- Interface design (UI + chat interface + programmatic API)
- Updated Python module tree
- Scoring formula (matching the design.md formula)
- FGS DB schema (new tables)
- Integration with existing lab MCP server

---

## Tests

All tests run in `conda activate test_langchain_env`:

```bash
cd /home/toffe/workspace/workerxy
conda activate test_langchain_env
python -m pytest evaluator/tests/ -v
```

| Test File | Tests |
|---|---|
| `test_topology_analyzer.py` | Parse mock EVE-NG YAML → CanonicalGraph, node role inference |
| `test_fault_generator.py` | LLM generates valid FaultScenario, scenario has required fields, difficulty levels produce appropriate complexity |
| `test_injector.py` | `cli_command_builder` returns correct commands per vendor+fault, mock SSH injection succeeds |
| `test_scoring_engine.py` | Perfect scores, workaround scores, failure scores, heuristic fallback |
| `test_fgs_db.py` | Full round-trip: save_scenario → save_run → add_evaluation → compute_stats |
| `test_campaign_runner.py` | End-to-end mock campaign: mock EVE-NG + mock NOC agent + real scoring |

---

## Resolved Design Decisions

Based on user feedback, the following architectural decisions are established:
1. **Network Connectivity**: The injector will use the existing lab MCP server (which has console connections) and the existing `mcp_server.py` SSH capabilities instead of introducing standalone Netmiko scripts.
2. **NOC Agent Triggering**: Campaigns will feature a "Human in the loop" verification step initially. A notification allows the human to review the generated fault and manually trigger the NOC agent. A UI toggle will allow disabling this for full automation later.
3. **LLM Models**: The models for the Evaluator Judge and Fault Generator will not be hardcoded. They will be configurable variables inherited directly from the user's selections in the Streamlit UI (e.g. defaulting to `gpt-5.1`).
4. **CLI Vendor Support**: Vendor names will be inferred directly from the topology diagram PNG or the EVE-NG topology data, giving the LLM the context it needs to generate vendor-appropriate CLI commands without requiring static templates.

---

## Verification Plan

### Automated Tests
```bash
conda activate test_langchain_env
cd /home/toffe/workspace/workerxy
python -m pytest evaluator/tests/ -v --tb=short
```

### Manual End-to-End Test
1. Start EVE-NG lab with a simple OSPF topology (R1–R2–R3).
2. Open Streamlit app → "🔬 FGS Evaluator" tab.
3. Enter lab path, set difficulty=1, click "Run Campaign".
4. Verify: fault is injected (e.g. interface shuts down).
5. Verify: NOC agent receives the symptom prompt and investigates.
6. Verify: Evaluator scores the result and displays radar chart.
7. Verify: Data persists in `~/.net-deepagent/db/fgs/fgs.db`.
8. Ask agent in chat: *"Run a fault evaluation on /ospf_lab.unl at difficulty 2"* → verify it delegates to fgs_agent.
