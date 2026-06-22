# agent_accuracy_blueprint.md

## Objective

Measure how accurately the agentic system identifies root causes and recommends resolutions.

This metric should answer:

* Was the diagnosis correct?
* Was the recommendation correct?
* Is the agent overconfident?
* Is accuracy improving over time?

---

# Architecture

```text
Operational Agent
        |
        v
Incident Resolution
        |
        v
Flight Recorder
        |
        v
Accuracy Pipeline
        |
        +---- Human Reviewer
        |
        +---- Accuracy Reviewer Agent
        |
        v
Accuracy Database
        |
        v
Dashboard
```

---

# Phase 1 - Human Validation

Initially accuracy cannot be automated.

Human reviewers establish ground truth.

## Workflow

1. Agent resolves incident.
2. Resolution record created.
3. Incident enters review queue.
4. Engineer validates result.
5. Accuracy score assigned.

---

# Accuracy Labels

Use four labels.

## CORRECT

Agent identified root cause accurately.

Example:

Agent:
BGP Authentication Failure

Actual:
BGP Authentication Failure

---

## PARTIALLY_CORRECT

Agent identified the correct area but not exact root cause.

Example:

Agent:
Routing Issue

Actual:
BGP MD5 Mismatch

---

## INCORRECT

Diagnosis differs from actual root cause.

Example:

Agent:
Firewall ACL

Actual:
Optical Link Failure

---

## UNKNOWN

Insufficient evidence to determine correctness.

---

# Review Queue

Every resolved incident creates a review task.

Required fields:

* incident_id
* timestamp
* agent_diagnosis
* confidence_score
* recommended_fix
* reasoning_trace
* tool_outputs

---

# Sampling Strategy

Do not review every incident.

Review:

* All critical incidents
* All failed incidents
* Random 10% of successful incidents

---

# Storage Model

Table: accuracy_reviews

Fields:

* review_id
* incident_id
* agent_id
* diagnosis
* confidence
* reviewer
* review_result
* comments
* timestamp

---

# Accuracy Formula

Basic:

accuracy =
correct / total_reviewed

Weighted:

correct = 1.0
partial = 0.5
incorrect = 0

weighted_accuracy =
(sum of scores) / total_reviews

---

# Confidence Calibration

Store:

* confidence
* review_result

Purpose:

Detect overconfidence.

Example:

95% confidence
Incorrect diagnosis

This is more dangerous than:

60% confidence
Incorrect diagnosis

---

# Accuracy Reviewer Agent

Phase 2 introduces a reviewer agent.

Responsibilities:

* Compare diagnosis to ticket notes.
* Compare diagnosis to final resolution.
* Propose review result.
* Generate explanation.

Human reviewer validates disagreements.

---

# Dashboard

Display:

## Accuracy

* Overall accuracy
* Weighted accuracy
* Weekly trend

## Confidence

* Average confidence
* Overconfidence score

## Breakdown

* Per agent
* Per domain
* Per incident type

Examples:

DNS Agent: 95%
Routing Agent: 97%
Firewall Agent: 82%

---

# Future Enhancements

## Per Tool Accuracy

Determine whether certain tools lead to better outcomes.

Example:

show tool accuracy ranking

---

## Per Agent Accuracy

Rank all agents.

---

## Auto-Learning

Use reviewed incidents as training data.

Build:

* Fine tuning datasets
* Evaluation datasets
* Regression tests

---

# Success Criteria

The service is successful when it can answer:

* Which agent is most accurate?
* Which domain has the highest error rate?
* Is accuracy improving?
* Is confidence aligned with reality?
* Which incidents require human review?
* Which tools contribute most to successful outcomes?
