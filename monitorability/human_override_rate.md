# Human Override Service

## Purpose
Track how often engineers reject agent recommendations.

## Inputs

- incident_id
- agent_recommendation
- engineer_action

## Processing

override if:
engineer_action != agent_recommendation

## Storage

override_events

- incident_id
- recommendation
- final_action
- override_flag

## Metrics

override_rate =
overrides /
total_recommendations

## API

POST /metrics/override/event

GET /metrics/override-rate