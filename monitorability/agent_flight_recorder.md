# Agent Flight Recorder

## Purpose
Record everything for debugging and replay.

## Inputs

All agent activities.

## Capture

- prompt
- context
- reasoning
- tool calls
- tool results
- handoffs
- final answer

## Storage

agent_trace

- trace_id
- incident_id
- event_type
- payload
- timestamp

## Features

Replay Investigation

Timeline View

Root Cause Analysis

## API

POST /trace/event

GET /trace/{incident_id}

GET /trace/{trace_id}