# Reasoning Depth Service

## Purpose
Measure complexity of investigations.

## Inputs

- incident_id
- reasoning_steps

## Example

Step 1:
Check Interface

Step 2:
Check OSPF

Step 3:
Check ACL

## Storage

reasoning_events

- incident_id
- step_count

## Metrics

average_reasoning_depth

max_depth

depth_distribution

## API

POST /metrics/reasoning/event

GET /metrics/reasoning-depth