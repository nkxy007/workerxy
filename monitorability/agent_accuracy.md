# Agent Accuracy Service

## Purpose
Measure how often the agent reaches the correct conclusion.

## Inputs
- incident_id
- agent_diagnosis
- final_human_diagnosis
- resolution_status

## Processing
1. Compare agent diagnosis with final diagnosis.
2. Mark:
   - correct
   - partially_correct
   - incorrect

## Storage

accuracy_events

- incident_id
- timestamp
- agent_diagnosis
- final_diagnosis
- result

## Metrics

accuracy =
correct_incidents / total_validated_incidents

## API

POST /metrics/accuracy/event

GET /metrics/accuracy