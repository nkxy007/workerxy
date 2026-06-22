# Auto Resolution Rate Service

## Purpose
Measure percentage of incidents resolved without human intervention.

## Inputs

- incident_id
- resolved_by
- resolution_status

## Values

resolved_by:
- agent
- human
- hybrid

## Processing

auto_resolution_rate =
agent_resolved_incidents /
total_incidents

## Storage

resolution_events

- incident_id
- resolved_by
- timestamp

## API

POST /metrics/resolution/event

GET /metrics/auto-resolution