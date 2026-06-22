# Agent Handoff Service

## Purpose
Measure effectiveness of agent-to-agent collaboration.

## Inputs

- source_agent
- target_agent
- task_id
- outcome

## Outcomes

- success
- failure

## Storage

handoff_events

- task_id
- source_agent
- target_agent
- outcome

## Metrics

handoff_success_rate =
successful_handoffs /
total_handoffs

average_hops_per_task

## API

POST /metrics/handoff/event

GET /metrics/handoff-summary