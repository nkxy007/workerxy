# Tool Success Service

## Purpose
Measure reliability of tools invoked by agents, helping identify brittle tools and categorize failure types.

## Inputs

- tool_name
- execution_status
- duration_ms
- agent_id (NEW)
- session_id (NEW)
- error_message (NEW)
- retry_count (NEW)
- tool_category (e.g., file, network, memory) (NEW)

## Status

- success
- timeout
- error (further broken down into: auth_error, validation_error, network_error, internal_error)

## Storage

tool_events

- event_id
- tool_name
- tool_category
- agent_id
- session_id
- status
- error_type (if applicable)
- retry_count
- duration_ms
- timestamp

## Metrics

- success_rate = successful_calls / total_calls
- failure_rate = failed_calls / total_calls
- average_latency
- p95_latency
- error_distribution (count per error_type)

### Aggregation Windows
- Real-time (1m, 5m)
- Historical (1h, 1d, 7d)

## API

- POST /metrics/tool/event
- GET /metrics/tool-summary
- GET /metrics/tool-events?agent_id={id}&session_id={id}