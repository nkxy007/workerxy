# Tool Success Service

## Purpose
Measure reliability of tools invoked by agents.

## Inputs

- tool_name
- execution_status
- duration_ms

## Status

- success
- timeout
- error

## Storage

tool_events

- tool_name
- status
- duration_ms
- timestamp

## Metrics

success_rate =
successful_calls /
total_calls

average_latency

failure_rate

## API

POST /metrics/tool/event

GET /metrics/tool-summary