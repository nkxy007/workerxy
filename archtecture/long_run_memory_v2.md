# WorkerXY Mission Knowledge Graph
## Build Guide for Long-Running Multi-Agent Executions

**Version:** 1.0  
**Status:** Proposed Architecture  
**Project:** WorkerXY

---

## 1. Purpose

WorkerXY is a multi-agent system built around:

- A **Main Agent** responsible for planning and orchestration.
- Multiple **Subagents** responsible for domain-specific execution.
- Existing memory layers:
  - **Volatile Memory**
  - **Episodic Memory**
  - **Semantic Memory**

This document defines a **Mission Knowledge Graph (MKG)** and a complementary **State Transition Graph (STG)** to make long-running executions durable, recoverable, explainable, and context-efficient.

The central architectural principle is:

> WorkerXY should not remember conversations. It should remember the state of the work: goals, tasks, evidence, decisions, dependencies, artifacts, progress, and outcomes.

The graph is therefore **not a graph of LLM prompts or hidden chain-of-thought**.

It is a structured representation of the mission being executed.

---

# 2. Problems This Architecture Solves

Long-running agents encounter several problems:

- Context windows grow continuously.
- Important decisions become buried in old conversations.
- The Main Agent may lose track of why a decision was made.
- Subagents may produce large amounts of transient output.
- Agents can crash or restart midway through a mission.
- Previous decisions may become invalid after new evidence appears.
- Multiple subagents may depend on the same decision or artifact.
- Replaying the entire conversation is expensive and unreliable.

The Mission Knowledge Graph addresses these problems by separating:

1. **Mission knowledge**
2. **Execution state**
3. **Memory**
4. **Audit history**
5. **LLM context**

---

# 3. Core Architecture

```text
                         USER
                           |
                           v
                    +-------------+
                    | Main Agent  |
                    | Orchestrator|
                    +------+------+
                           |
             +-------------+-------------+
             |             |             |
             v             v             v
        Network Agent  Security Agent  Cloud Agent
             |             |             |
             +-------------+-------------+
                           |
                           v
                 +---------------------+
                 | WorkerXY Harness    |
                 +----------+----------+
                            |
          +-----------------+------------------+
          |                 |                  |
          v                 v                  v
   Mission Knowledge   State Transition    Context Builder
       Graph               Graph               |
          |                 |                  |
          +-----------------+------------------+
                            |
                            v
                    Memory Subsystem
                    /      |       \
                   /       |        \
                  v        v         v
             Volatile   Episodic   Semantic
```

---

# 4. Two Complementary Graphs

WorkerXY should maintain two related but distinct graphs.

## 4.1 Mission Knowledge Graph

The Mission Knowledge Graph answers:

> What does WorkerXY currently know about this mission?

It contains:

- Goals
- Plans
- Tasks
- Decisions
- Evidence
- Artifacts
- Agents
- Validations
- Outcomes
- Dependencies
- Checkpoints
- References to memory

It is primarily a **knowledge and dependency graph**.

---

## 4.2 State Transition Graph

The State Transition Graph answers:

> What state is the mission in, and what execution states can come next?

Example:

```text
Planning
    |
    v
Inventory
    |
    v
Configuration
    |
    v
Validation
    |
    +-------------> Failed
    |                 |
    |                 v
    |              Rollback
    |                 |
    |                 v
    +------------ Reconfigure
                      |
                      v
                  Validation
                      |
                      v
                  Completed
```

It is primarily an **execution-control graph**.

---

# 5. Why Two Graphs?

Do not combine these concepts into one giant graph.

The State Transition Graph should remain relatively deterministic.

The Mission Knowledge Graph can grow dynamically as agents discover new information.

For example:

```text
STATE GRAPH

Configuration
      |
      v
Validation
      |
      v
Failed
```

The corresponding Mission Knowledge Graph may contain:

```text
Validation Failure
       |
       +--> Evidence
       |
       +--> Hypothesis
       |
       +--> Failed Decision
       |
       +--> New Task
       |
       +--> Retry Decision
```

The harness connects the two.

---

# 6. Mission Node

Every long-running execution starts with a Mission.

Example:

```json
{
  "id": "mission-001",
  "type": "mission",
  "goal": "Deploy EVPN fabric",
  "status": "running",
  "progress": 0.72,
  "current_phase": "validation",
  "current_checkpoint": "checkpoint-18"
}
```

Mission fields should include:

- `mission_id`
- `goal`
- `status`
- `progress`
- `current_phase`
- `created_at`
- `updated_at`
- `current_checkpoint`
- `parent_mission_id`
- `metadata`

---

# 7. Goal Nodes

Goals represent what the mission is trying to achieve.

Example:

```text
Mission
   |
   v
Deploy EVPN
   |
   +--> Configure Underlay
   |
   +--> Configure Overlay
   |
   +--> Validate
   |
   +--> Produce Report
```

Goals may have child goals.

Each goal should have:

- ID
- Description
- Parent goal
- Status
- Priority
- Completion percentage
- Owner
- Dependencies

---

# 8. Plan Nodes

The Main Agent creates plans.

```text
Goal
 |
 v
Plan
 |
 +--> Task A
 +--> Task B
 +--> Task C
```

Plans are mutable.

The Main Agent may revise the plan as evidence changes.

A plan revision should create a new plan version rather than silently overwriting the previous one.

---

# 9. Task Nodes

Tasks represent executable work.

Tasks are normally assigned to Subagents.

Example:

```json
{
  "id": "task-842",
  "type": "task",
  "owner_agent": "network-agent",
  "description": "Configure Spine-01",
  "status": "running",
  "priority": "high"
}
```

Task states:

```text
PENDING
READY
RUNNING
BLOCKED
SUCCEEDED
FAILED
CANCELLED
```

---

# 10. Agent Nodes

Every participating agent should have an identity in the graph.

Example:

```text
Main Agent
    |
    +--> Network Agent
    |
    +--> Security Agent
    |
    +--> Cloud Agent
```

Agent nodes should record:

- Agent ID
- Agent type
- Capabilities
- Current assignment
- Status
- Parent/orchestrator
- Execution metadata

The Main Agent owns orchestration.

Subagents own execution of their assigned tasks.

The harness owns persistence.

---

# 11. Evidence Nodes

Evidence is one of the most important graph primitives.

Evidence should represent information discovered during execution.

Examples:

```text
show bgp summary
        |
        v
BGP peer is Idle
```

```text
ping 10.10.10.1
        |
        v
Ping succeeds
```

```text
Packet capture
        |
        v
MTU mismatch detected
```

Evidence should be immutable.

Each evidence record should contain:

- Evidence ID
- Source
- Timestamp
- Agent
- Tool
- Raw artifact reference
- Structured interpretation
- Confidence
- Hash/checksum where appropriate

---

# 12. Hypothesis Nodes

Agents may create hypotheses while investigating a problem.

Example:

```text
Hypothesis A
BGP ASN mismatch

Hypothesis B
TCP connectivity problem

Hypothesis C
Firewall blocking TCP/179
```

Each hypothesis can be:

```text
OPEN
SUPPORTED
REJECTED
CONFIRMED
STALE
```

Evidence should connect to hypotheses.

```text
Evidence
   |
   +----supports----> Hypothesis A
   |
   +----rejects-----> Hypothesis B
```

This is more useful than storing a free-form reasoning transcript.

---

# 13. Decision Nodes

Decisions represent meaningful choices made by an agent.

Example:

```text
Decision

Use backup credentials
```

Metadata:

```json
{
  "decision_id": "decision-52",
  "reason": "AAA timeout",
  "confidence": 0.92,
  "agent": "network-agent"
}
```

A decision should reference:

- Supporting evidence
- Relevant hypotheses
- Constraints
- Agent
- Timestamp
- Confidence
- Result
- Downstream dependencies

---

# 14. Decision Dependency Graph

This is one of the most important features.

Example:

```text
Evidence A
    |
    v
Decision A
    |
    v
Task B
    |
    v
Decision B
    |
    v
Validation
    |
    v
Outcome
```

This allows WorkerXY to answer:

- Why was this decision made?
- Which evidence supported it?
- Which tasks depend on it?
- Which later decisions depend on it?
- What becomes invalid if this decision changes?

---

# 15. Decision Invalidation

Suppose:

```text
Decision A
   |
   v
Decision B
   |
   v
Decision C
```

New evidence disproves Decision A.

The harness should NOT simply delete A.

Instead:

```text
Decision A
status = INVALIDATED
```

Then traverse downstream dependencies:

```text
Decision A
   |
   +--> Decision B = STALE
   |
   +--> Decision C = STALE
```

The Main Agent is then notified that these decisions require reassessment.

This is critical for long-running missions.

---

# 16. Validation Nodes

Important decisions should eventually be validated.

```text
Decision
    |
    v
Validation
    |
    +--> PASS
    |
    +--> FAIL
```

A failed validation should generate an event and normally trigger a new reasoning cycle.

Example:

```text
Decision
   |
   v
Configuration
   |
   v
Validation FAILED
   |
   v
New Hypothesis
   |
   v
New Evidence
   |
   v
New Decision
```

This creates natural reasoning branches.

---

# 17. Artifact Nodes

Artifacts should be represented in the graph.

Examples:

```text
running.cfg
validation.json
rollback.cfg
topology.drawio
report.md
packet_capture.pcap
```

Artifacts should contain:

- ID
- Type
- Location/reference
- Created by
- Created at
- Hash
- Mission
- Related task
- Related decision

The graph stores metadata and references.

Large binary data should remain in external/local storage.

---

# 18. Event Nodes

Events form the immutable audit trail.

Example:

```text
10:10 SSH Connected
10:11 Config Uploaded
10:13 Validation Failed
10:15 Rollback
10:17 Retry Successful
```

Events should be append-only.

Do not use the graph as a replacement for a high-volume event store.

The graph can reference events or event summaries.

---

# 19. Checkpoint Nodes

Long-running missions require durable checkpoints.

Example:

```json
{
  "checkpoint_id": "checkpoint-18",
  "mission_id": "mission-001",
  "phase": "validation",
  "progress": 0.72,
  "active_tasks": [
    "task-842"
  ],
  "blocked_tasks": [
    "task-901"
  ],
  "active_agents": [
    "network-agent"
  ],
  "pending_decisions": [
    "decision-52"
  ]
}
```

A checkpoint represents a recoverable mission state.

---

# 20. Checkpoint Frequency

Do not checkpoint after every token or every LLM call.

Checkpoint after meaningful state changes:

- Phase completion
- Major task completion
- Important decision
- Validation failure
- Rollback
- Agent reassignment
- Plan revision
- Significant artifact creation
- Periodic time interval

The exact interval should be configurable.

---

# 21. Recovery

If WorkerXY crashes:

```text
WorkerXY Restart
       |
       v
Load Latest Checkpoint
       |
       v
Load Active State
       |
       v
Load Relevant Mission Graph
       |
       v
Load Relevant Semantic Memory
       |
       v
Reconstruct Volatile Memory
       |
       v
Resume State Transition
       |
       v
Main Agent Continues
```

The system should never need to replay the complete conversation.

---

# 22. Context Reconstruction

The LLM should NOT receive the entire Mission Knowledge Graph.

Instead, the Context Builder performs a targeted graph traversal.

Example:

```text
Current Task
     |
     v
Parent Goal
     |
     v
Dependencies
     |
     +--> Relevant Decisions
     |
     +--> Supporting Evidence
     |
     +--> Recent Validation
     |
     +--> Current Checkpoint
     |
     +--> Relevant Semantic Memory
```

Only the resulting subset is placed into the LLM context.

---

# 23. Context Budget

The Context Builder should have a hard token budget.

Example:

```text
System Instructions       2k
Mission State              1k
Current Task               1k
Relevant Decisions         2k
Evidence                   2k
Recent Tool Results        3k
Semantic Memory            2k
--------------------------------
Total                     13k
```

If the selected graph neighborhood exceeds the budget:

1. Rank nodes by relevance.
2. Prefer current-state nodes.
3. Prefer dependency ancestors.
4. Prefer recent evidence.
5. Use compact summaries for older nodes.
6. Remove low-value historical detail.

---

# 24. Graph Compaction

The graph itself will grow during a multi-day mission.

Compaction should therefore be hierarchical.

```text
Events
   |
   v
Event Summary
   |
   v
Task Summary
   |
   v
Phase Summary
   |
   v
Mission Summary
```

Do not destroy the original history.

Instead:

```text
ACTIVE GRAPH
    |
    +--> Compact summaries
    |
    +--> Archived historical graph
```

The active graph stays small.

The archive retains the complete history.

---

# 25. Graph Compaction Rules

A node may be compacted when:

- Task is completed.
- Phase is completed.
- Decision is no longer active.
- Evidence is old and no longer directly relevant.
- Event sequence has been summarized.
- Artifact is immutable.
- The mission has moved to a later phase.

Never compact away:

- Current goals
- Active tasks
- Unresolved hypotheses
- Active decisions
- Current dependencies
- Failed validations that affect current work
- Current checkpoint
- Critical constraints

---

# 26. Memory Integration

WorkerXY already has:

```text
Volatile Memory
Episodic Memory
Semantic Memory
```

The Mission Knowledge Graph should integrate with these rather than replace them.

### Volatile Memory

Contains the active execution state.

```text
Current task
Current tool output
Current variables
Current conversation
```

### Mission Knowledge Graph

Contains structured mission state.

```text
Goals
Tasks
Evidence
Decisions
Dependencies
Artifacts
Validation
```

### Episodic Memory

Contains completed experiences.

```text
Mission episode
Troubleshooting episode
Deployment episode
```

### Semantic Memory

Contains reusable knowledge.

```text
Network facts
Procedures
Known patterns
Customer-specific knowledge
```

---

# 27. Memory Promotion

A useful promotion pipeline is:

```text
Volatile
   |
   v
Mission Knowledge Graph
   |
   v
Episodic Memory
   |
   v
Semantic Memory
```

Example:

```text
Tool Output
    |
    v
Evidence
    |
    v
Decision
    |
    v
Successful Outcome
    |
    v
Episode
    |
    v
Reusable Procedure
```

Not everything should reach semantic memory.

Only reusable, validated knowledge should be promoted.

---

# 28. Main Agent Interaction

The Main Agent should interact with the harness through explicit operations.

Example conceptual API:

```text
create_mission()
create_goal()
create_plan()
create_task()
assign_task()
record_evidence()
create_hypothesis()
record_decision()
record_validation()
create_artifact()
create_checkpoint()
query_dependencies()
invalidate_decision()
get_current_state()
build_context()
```

The Main Agent should not manipulate raw database records directly.

---

# 29. Subagent Interaction

Subagents should have a simpler interface.

A Subagent should be able to:

```text
start_task()
record_evidence()
propose_hypothesis()
propose_decision()
complete_task()
report_failure()
request_context()
```

The harness validates and persists these operations.

This keeps Subagents focused on execution.

---

# 30. Harness as the Authority

The harness is the authoritative state manager.

The LLM is NOT authoritative.

For example, if the Main Agent says:

```text
Task completed.
```

the harness should verify that the task state can legitimately transition:

```text
RUNNING -> SUCCEEDED
```

Similarly:

```text
Decision invalidated
```

should trigger dependency analysis.

This prevents the LLM from corrupting mission state.

---

# 31. State Transition Rules

Define explicit state machines.

Example:

```text
PENDING
   |
   v
READY
   |
   v
RUNNING
   |
   +------> BLOCKED
   |           |
   |           v
   |         READY
   |
   +------> SUCCEEDED
   |
   +------> FAILED
```

The harness should reject illegal transitions.

---

# 32. Mission State Machine

At a higher level:

```text
CREATED
   |
   v
PLANNING
   |
   v
EXECUTING
   |
   +----> PAUSED
   |
   +----> RECOVERING
   |
   +----> FAILED
   |
   v
VALIDATING
   |
   v
COMPLETED
```

The State Transition Graph controls this lifecycle.

---

# 33. Multi-Agent Coordination

Example:

```text
Main Agent
    |
    +--> Network Agent
    |       |
    |       +--> Evidence
    |       +--> Decision
    |
    +--> Security Agent
    |       |
    |       +--> Evidence
    |       +--> Decision
    |
    +--> Cloud Agent
            |
            +--> Evidence
            +--> Decision
```

The Main Agent should receive summaries rather than complete subagent histories.

Example:

```text
Network Agent

Task: BGP validation

Status: FAILED

Finding:
ASN mismatch

Evidence:
3 supporting observations

Confidence:
0.97

Recommendation:
Update peer ASN
```

---

# 34. Cross-Agent Dependencies

The graph should support dependencies across agents.

Example:

```text
Network Decision
      |
      v
Security Task
      |
      v
Security Decision
      |
      v
Network Validation
```

This allows agents to work asynchronously while preserving dependencies.

---

# 35. Blocking

Tasks should explicitly record blocking dependencies.

Example:

```text
Cloud Task
Status: BLOCKED

Blocked By:
Security Decision #42
```

When Decision #42 becomes valid:

```text
Security Decision #42
        |
        v
Cloud Task -> READY
```

The harness can automatically wake the appropriate agent.

---

# 36. Graph Query Examples

The harness should eventually support queries such as:

```text
Find all decisions supporting Goal A.

Find all tasks blocked by Decision 52.

Find all evidence supporting Hypothesis 3.

Find unresolved hypotheses.

Find failed validations in the current phase.

Find artifacts created by Network Agent.

Find all downstream decisions affected by Decision 52.

Find the dependency chain leading to the current task.

Find the latest valid checkpoint.

Find what changed since Checkpoint 18.
```

---

# 37. Long-Running Mission Example

Consider a 48-hour network migration.

```text
MISSION
  |
  +--> Phase 1: Discovery
  |
  +--> Phase 2: Preparation
  |
  +--> Phase 3: Migration
  |
  +--> Phase 4: Validation
  |
  +--> Phase 5: Closure
```

During Phase 3:

```text
Migration
   |
   v
Validation Failure
   |
   v
Hypothesis: MTU mismatch
   |
   v
Evidence: Packet capture
   |
   v
Decision: Increase MTU
   |
   v
Configuration
   |
   v
Validation
   |
   v
Success
```

Hours later, the Main Agent can still reconstruct exactly why the configuration was changed.

---

# 38. Handling Agent Restart

Suppose the Network Agent crashes during Task 842.

WorkerXY should not restart the entire mission.

Instead:

```text
Checkpoint
   |
   v
Task 842
status = RUNNING
   |
   v
Agent failure detected
   |
   v
Task 842 -> READY
   |
   v
Assign replacement Network Agent
```

The replacement agent receives:

- Task definition
- Relevant goal
- Dependencies
- Latest evidence
- Previous decisions
- Relevant artifacts
- Current checkpoint

It does not need the previous agent's full conversation.

---

# 39. Handling Main Agent Restart

If the Main Agent crashes:

```text
Restart Main Agent
       |
       v
Load Mission
       |
       v
Load Checkpoint
       |
       v
Load Current State Graph
       |
       v
Query Active Tasks
       |
       v
Query Outstanding Decisions
       |
       v
Rebuild Context
       |
       v
Continue Planning
```

This is one of the primary benefits of separating state from the LLM.

---

# 40. Persistence Architecture

A practical first implementation could use:

```text
SQLite / PostgreSQL
        |
        +--> Mission metadata
        +--> Graph nodes
        +--> Graph relationships
        +--> Checkpoints
        +--> Agent state
```

For high-scale deployments, evaluate:

- PostgreSQL + graph-style relationship tables
- Neo4j
- Other graph databases

Do not introduce a graph database simply because the architecture is called a graph.

Start with the simplest persistence layer that supports the required queries.

---

# 41. Recommended Initial Data Model

Node table:

```text
nodes
-----
id
mission_id
type
status
version
created_at
updated_at
created_by
data
```

Relationship table:

```text
edges
-----
id
mission_id
source_id
target_id
relationship_type
created_at
metadata
```

Event table:

```text
events
------
id
mission_id
timestamp
agent_id
event_type
payload
```

Checkpoint table:

```text
checkpoints
-----------
id
mission_id
created_at
state
```

This model can be implemented in PostgreSQL initially.

---

# 42. Versioning

Important graph entities should be versioned.

Example:

```text
Decision v1
    |
    v2
    |
    v3
```

Never silently mutate historical decisions.

Instead create a new version and mark the previous version:

```text
SUPERSEDED
```

This provides temporal traceability.

---

# 43. Temporal Queries

The architecture should support questions such as:

```text
What did WorkerXY believe at 10:30?

What decisions existed before the rollback?

Which evidence caused the plan revision?

What changed between Checkpoint 10 and Checkpoint 11?
```

This makes debugging long-running missions significantly easier.

---

# 44. Confidence Management

Evidence, hypotheses, and decisions can carry confidence.

Example:

```text
Hypothesis
Confidence: 0.62

New Evidence

Confidence: 0.91

Validation

Confidence: confirmed
```

Confidence should not be treated as absolute truth.

It is metadata for prioritisation and reassessment.

---

# 45. Contradictions

The graph should explicitly support contradictory evidence.

Example:

```text
Evidence A
   |
   v
Hypothesis X

Evidence B
   |
   v
rejects
   |
   v
Hypothesis X
```

This should trigger a reassessment rather than silently replacing information.

---

# 46. Replanning

The Main Agent should replan when:

- A critical decision is invalidated.
- A task fails repeatedly.
- New evidence contradicts the current plan.
- A dependency becomes unavailable.
- A validation fails.
- A subagent reports an unexpected condition.

Replanning creates a new plan version.

```text
Plan v1
   |
   v
Validation Failure
   |
   v
Plan v2
```

---

# 47. Context Retrieval Strategy

Context retrieval should use a combination of:

1. Graph traversal
2. Semantic retrieval
3. Recency
4. Task relevance
5. Dependency relevance
6. Confidence
7. Current execution state

A simple relevance score could be conceptualised as:

```text
relevance =
    task_similarity
  + dependency_score
  + recency_score
  + confidence_score
  + state_importance
```

The exact implementation can evolve.

---

# 48. Important Design Rule

Do not turn the Mission Knowledge Graph into a second conversation history.

Bad:

```text
Node:
"Agent said..."
```

Better:

```text
Decision:
"Use backup credentials"

Reason:
"AAA server timeout"

Evidence:
"Authentication requests timed out"

Confidence:
0.92
```

The graph stores structured mission facts, not transcripts.

---

# 49. Implementation Phases

## Phase 1 — Core Mission State

Implement:

- Mission
- Goal
- Task
- Agent
- State transitions
- Checkpoints

Goal:

Recover a running mission after process restart.

---

## Phase 2 — Evidence and Decisions

Add:

- Evidence
- Hypotheses
- Decisions
- Validations
- Decision dependencies

Goal:

Allow WorkerXY to reconstruct why important decisions were made.

---

## Phase 3 — Context Builder

Implement:

- Graph traversal
- Relevance ranking
- Context budget
- Context compression

Goal:

Generate small, task-specific prompts.

---

## Phase 4 — Memory Integration

Connect:

- Volatile Memory
- Episodic Memory
- Semantic Memory

Implement memory promotion rules.

Goal:

Turn successful mission experiences into reusable knowledge.

---

## Phase 5 — Recovery

Implement:

- Main Agent restart
- Subagent restart
- Task reassignment
- Checkpoint recovery
- Stale decision detection

Goal:

Survive failures without restarting the mission.

---

## Phase 6 — Graph Compaction

Implement:

- Event summaries
- Task summaries
- Phase summaries
- Mission summaries
- Historical archive

Goal:

Support multi-day or multi-week missions without unbounded active state.

---

## Phase 7 — Advanced Reasoning Graph

Add:

- Contradiction detection
- Decision invalidation propagation
- Dependency analysis
- Confidence evolution
- Graph-based replanning
- Cross-agent reasoning dependencies

Goal:

Allow WorkerXY to reason over the structure of previous work.

---

# 50. First MVP

Do NOT build the entire architecture initially.

The first useful MVP should contain only:

```text
Mission
Goal
Task
Agent
Evidence
Decision
Checkpoint
Dependency
```

With these operations:

```text
create_mission()
create_task()
assign_task()
record_evidence()
record_decision()
complete_task()
create_checkpoint()
get_current_state()
get_dependencies()
restore_checkpoint()
```

If this works reliably, expand the graph.

---

# 51. Success Criteria

The architecture should eventually demonstrate:

### Long-running execution

WorkerXY can execute for many hours without requiring the entire conversation history.

### Recovery

WorkerXY can restart and continue from the latest valid state.

### Explainability

WorkerXY can explain which evidence led to an important decision.

### Dependency awareness

WorkerXY can identify downstream decisions affected by a changed decision.

### Multi-agent coordination

Subagents can work independently while sharing structured mission state.

### Context efficiency

The LLM receives a small relevant context instead of the entire mission history.

### Historical traceability

The system can reconstruct how the mission evolved.

---

# 52. Final Architecture

The target WorkerXY architecture becomes:

```text
                         USER
                           |
                           v
                    +-------------+
                    | Main Agent  |
                    +------+------+
                           |
                 +---------+---------+
                 |                   |
                 v                   v
          State Transition      Mission Knowledge
               Graph                 Graph
                 |                   |
                 +---------+---------+
                           |
                           v
                     WorkerXY
                       Harness
                           |
       +-------------------+-------------------+
       |                   |                   |
       v                   v                   v
 Context Builder     Checkpoint Manager   Memory Manager
       |                   |                   |
       |                   |          +--------+--------+
       |                   |          |        |        |
       |                   |          v        v        v
       |                   |      Volatile Episodic Semantic
       |                   |
       +-------------------+
               |
               v
        Network Agent
        Security Agent
        Cloud Agent
        Other Subagents
```

---

# 53. Architectural Principle

The most important principle of this design is:

> **The LLM is the reasoning engine. The harness is the state authority. The Mission Knowledge Graph is the durable representation of the work.**

The LLM can forget.

The LLM can restart.

A Subagent can disappear.

The Main Agent can be replaced.

The mission should continue.

That is the fundamental purpose of this architecture.
