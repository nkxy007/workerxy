# Fault Generator System (FGS)

## Goal

Create a scalable system that automatically:

1. Understands arbitrary network topologies.
2. Generates realistic faults.
3. Injects faults into a test lab.(using the lab agent and mcp-lab?)
4. Lets the workerxy agent discover and remediate them.
5. Evaluates the quality of diagnosis and remediation.
6. Produces a score and stores the results for future learning.

---

# Architecture

                +---------------------+
                | Topology Analyzer   |
                +----------+----------+
                           |
                           v
                +---------------------+
                | Fault Generator      |
                | (Generator Agent)    |
                +----------+----------+
                           |
                           v
                +---------------------+
                | Fault Injector       |
                | (Test Network)       |
                +----------+----------+
                           |
                           v
                +---------------------+
                | NOC Agent            |
                | (Detector/Fixer)     |
                +----------+----------+
                           |
                           v
                +---------------------+
                | Evaluator Agent      |
                | (Judge/Scoring)      |
                +----------+----------+
                           |
                           v
                +---------------------+
                | Knowledge Database   |
                | Metrics + History    |
                +---------------------+

---

# Main Components

## 1. Topology Analyzer

### Purpose

Understand the lab before creating faults.

### Inputs

- Diagrams
- YAML topology files
- NetBox inventory
- GNS3/EVE-NG/CML
- Device inventory
- LLDP/CDP discovery

### Output

Canonical graph representation.

Example:

```python
{
    "nodes": [
        {
            "id":"R1",
            "vendor":"Cisco",
            "os":"IOS-XE",
            "role":"core_router"
        }
    ],
    "links":[
        {
            "src":"R1",
            "dst":"SW1"
        }
    ]
}
```

---

# 2. Device Capability Database

Maps:

Device type → Supported fault types

Example:

```yaml
router:
    - interface_shutdown
    - bgp_neighbor_down
    - ospf_mismatch
    - high_cpu

switch:
    - vlan_mismatch
    - stp_loop
    - port_shutdown

firewall:
    - acl_block
    - nat_failure

wan:
    - latency
    - packet_loss
```

---

# 3. Fault Generator Agent

## Goal

Think like an experienced network engineer.

Input:

Topology graph

Output:

Fault scenario.

Example:

```yaml
fault_id: F123
device: R2
fault_type: ospf_area_mismatch
severity: medium
expected_symptom:
    - adjacency_down
expected_root_cause:
    - area_mismatch
expected_fix:
    - area correction
```

---

# Fault Difficulty Levels

### Level 1

Single fault.

Examples:

- Interface shutdown
- CPU spike
- Packet loss

### Level 2

Multiple related faults.

Example:

- Interface down
- OSPF neighbor lost

### Level 3

Cross-domain faults.

Example:

BGP issue causing:

- Reachability failures
- DNS failures
- Application degradation

### Level 4

Hidden root causes.

Symptoms appear elsewhere.

Example:

Firewall ACL causing application timeout.

### Level 5

Chaos scenarios.

Multiple simultaneous failures.

---

# 4. Fault Injection Engine

Purpose:

Transform abstract faults into real changes.

## Supported Lab Platforms

- EVE-NG
- CML
- GNS3
- Containerlab
- Mininet
- Physical lab

---

# Injection Methods

## CLI

Example:

```python
interface Gig0/0
shutdown
```

## API

Cisco DNAC

Netconf

RESTCONF

gNMI

SSH

Ansible

Nornir

PyATS

NAPALM

---

# Injection Workflow

Generator says:

```yaml
fault:
    interface_down
device:
    R3
```

Injector performs:

```python
ssh.execute(
    device="R3",
    command="""
    interface g0/1
    shutdown
    """
)
```

Stores:

```yaml
ground_truth:
    fault_type: interface_down
    device: R3
```

---

# 5. NOC Agent

Already exists.

Responsibilities:

- Observe telemetry
- Investigate
- Diagnose
- Fix
- Verify restoration

Produces:

```yaml
root_cause:
    interface_down

fix_applied:
    no shutdown

confidence:
    0.94
```

---

# 6. Evaluator Agent

Acts like a judge.

Inputs:

Ground truth

Generated fault

Expected symptoms

Expected fix

Agent actions

Agent logs

Telemetry

Final network state

---

# Evaluation Dimensions

## Detection Accuracy

Did agent find correct fault?

Score:

0-100

---

## Root Cause Accuracy

Did it identify the actual cause?

Example:

Expected:

```yaml
ospf_area_mismatch
```

Actual:

```yaml
link_down
```

Score:

50%

---

## Repair Accuracy

Was the fix correct?

Example:

Expected:

```yaml
no shutdown
```

Actual:

```yaml
clear ip route *
```

Low score.

---

## Time To Detect

TTD

Measures:

seconds

---

## Time To Repair

TTR

Measures:

seconds

---

## Blast Radius

Did the fix introduce more problems?

Penalty score applied.

---

## Number Of Actions

Measures efficiency.

Too many actions reduce score.

---

## Confidence Calibration

High confidence + wrong answer = penalty.

---

# Network State Validator

Checks whether services are restored.

Examples:

BGP UP?

OSPF neighbors UP?

Ping successful?

Application healthy?

Routing table restored?

Traffic flowing?

DNS working?

User SLA restored?

Produces:

```yaml
service_restored: true
```

---

# Final Score

Weighted:

```python
score =
0.25*detection_accuracy +
0.25*root_cause_accuracy +
0.20*repair_accuracy +
0.10*time_score +
0.10*efficiency +
0.10*service_restoration
```

Produces:

```yaml
overall_score: 92
grade: A
```

---

# Knowledge Database

Stores:

Fault

Topology

Symptoms

Logs

Actions

Metrics

Scores

Root cause

Repair steps

Success/failure

Allows replay later.

---

# Future Enhancement

Generator Agent and Evaluator Agent become adversaries.

Generator objective:

Create harder scenarios.

Evaluator objective:

Find weaknesses.

Over time:

Generator learns to create more realistic failures.

NOC Agent becomes stronger.

Equivalent to GAN training:

Generator <-----> NOC Agent + Evaluator

creating a continuously improving autonomous network engineer.

---

# Proposed Python Modules

```text
fault_generator/
│
├── topology/
│      parser.py
│      graph_builder.py
│
├── generator/
│      generator_agent.py
│      scenario_builder.py
│      capability_db.py
│
├── injector/
│      injector_engine.py
│      ssh_injector.py
│      netconf_injector.py
│      restconf_injector.py
│      gnmi_injector.py
│
├── evaluator/
│      evaluator_agent.py
│      scoring_engine.py
│      service_validator.py
│
├── replay/
│      replay_engine.py
│
├── storage/
│      fault_db.py
│      metrics_db.py
│
└── orchestration/
       campaign_runner.py
```

---

# Ultimate Vision

Train and benchmark NOC agents exactly the same way cybersecurity teams run attack simulations.

Generator Agent = Red Team

NOC Agent = Blue Team

Evaluator Agent = Judge

Knowledge DB = Memory

Together they create a self-improving autonomous network operations platform.