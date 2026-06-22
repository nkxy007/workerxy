# Agent Efficiency Service

## Purpose
Detect excessive tool usage and loops for any given task.

## Inputs

- task_id
- session_id
- tool_calls
- elapsed_time
- task_status

## Storage

efficiency_events

- task_id
- session_id
- tool_call_count
- duration_seconds
- task_status

## Metrics

avg_tool_calls_per_task

avg_task_duration

tool_calls_to_success_ratio

## API

POST /metrics/efficiency/event

GET /metrics/efficiency-summary