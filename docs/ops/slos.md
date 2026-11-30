# Service level objectives

Simple targets for a portfolio-sized stack, each measured from a metric on the Grafana dashboard. Error budget = 100 % minus the target, over 30 days.

| # | SLO | Target | Measured by (PromQL) | Budget (30 days) |
|---|---|---|---|---|
| 1 | Intake availability: `POST /v1/complaints` answers without a 5xx | 99.5 % | `1 - sum(rate(riq_http_requests_total{route="/v1/complaints",status=~"5.."}[30d])) / sum(rate(riq_http_requests_total{route="/v1/complaints"}[30d]))` | 3.6 h of failures |
| 2 | Intake latency: p95 under 1 s (the pipeline runs on the queue, intake only stores and enqueues) | 99 % of 5-min windows | `histogram_quantile(0.95, sum by (le) (rate(riq_http_request_duration_seconds_bucket{route="/v1/complaints"}[5m]))) < 1` | 7.2 h |
| 3 | Draft ready: a pipeline run (classify → verify → draft) finishes within 5 minutes | 95 % | `sum(rate(riq_job_duration_seconds_bucket{le="300.0"}[30d])) / sum(rate(riq_job_duration_seconds_count[30d]))` (run time; queue wait shows in `riq_queue_jobs`) | 5 % of runs |
| 4 | Nothing silently lost: dead-letter list empty | 0 items for more than 24 h | `riq_dead_letter_size` (alert fires at once) | none: each item gets a person |
| 5 | RBI deadline: no open case older than 30 days | 100 % | `riq_rbi_deadline_breaches == 0` (alert at 25 days) | none: a regulatory limit |
| 6 | Backups: a verified backup younger than 26 h, and a restore drill passed in the last 31 days | 100 % | backup file age; drill output | none |

Rules:

- When an error budget is spent, reliability work comes before new features until it recovers.
- SLOs 4–6 have no budget: they are promises to customers and the regulator, so every miss gets a postmortem.
- The LLM provider has no SLO of ours: its failures are absorbed by the fallback chain and human review, and show up in SLO 3.
- Review the targets after a month of real traffic; they are a starting point, not measured history.
