-- Run with: bq query --use_legacy_sql=false < deploy/gcp/bigquery.sql
-- Replace the project placeholder before applying.
CREATE SCHEMA IF NOT EXISTS `YOUR_GCP_PROJECT.horizonvigil_agent`
OPTIONS(location = 'US');

CREATE TABLE IF NOT EXISTS `YOUR_GCP_PROJECT.horizonvigil_agent.operator_audit` (
  event_id STRING NOT NULL,
  actor STRING NOT NULL,
  role STRING NOT NULL,
  method STRING NOT NULL,
  route STRING NOT NULL,
  status_code INT64 NOT NULL,
  created_at TIMESTAMP NOT NULL
)
PARTITION BY DATE(created_at)
CLUSTER BY actor, route;
