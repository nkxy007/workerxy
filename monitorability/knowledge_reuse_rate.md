# Knowledge Reuse Service

## Purpose
Measure use of historical knowledge.

## Inputs

- incident_id
- retrieved_documents
- reused_solution

## Processing

reuse =
true if retrieved knowledge contributed
to final resolution

## Storage

knowledge_events

- incident_id
- document_ids
- reuse_flag

## Metrics

knowledge_reuse_rate =
reuse_events /
total_incidents

## API

POST /metrics/knowledge/event

GET /metrics/knowledge-summary