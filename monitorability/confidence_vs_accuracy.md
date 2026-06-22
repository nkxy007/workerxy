# Confidence Validation Service

## Purpose
Detect overconfident or underconfident agents.

## Inputs

- incident_id
- confidence_score
- accuracy_result

## Processing

Track:

High Confidence + Wrong
Low Confidence + Correct
High Confidence + Correct
Low Confidence + Wrong

## Storage

confidence_events

- incident_id
- confidence
- accuracy

## Metrics

Average Confidence

Overconfidence Score

high_confidence_wrong /
high_confidence_total

## Dashboard

Scatter Plot

X = confidence
Y = correctness

## API

POST /metrics/confidence/event

GET /metrics/confidence-analysis