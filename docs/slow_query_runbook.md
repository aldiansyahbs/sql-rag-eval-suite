# Slow query runbook

Use this runbook for PostgreSQL 14 or later. Diagnose with the actual production-like parameters and a read-only replica when possible. Do not add an index based only on a query's appearance.

## Triage thresholds

- Alert when a normalized query has p95 latency above **500 ms for 10 minutes** or p99 above **2 seconds for 5 minutes**.
- Treat a single execution above **5 seconds** on an interactive endpoint as an incident. Batch jobs are exempt only when their documented completion SLA is met.
- Investigate when `shared_blks_read / NULLIF(shared_blks_hit + shared_blks_read, 0)` exceeds **0.10** for a repeatedly executed query, or when a query reads more than **100,000 shared blocks** per call.
- For a healthy index scan, estimated versus actual row counts should generally differ by less than **10x** at each plan node. A larger gap is a statistics or selectivity investigation trigger, not an automatic index request.
- Keep database CPU below **70% sustained for 15 minutes** and storage queue depth below **10**. Above either threshold, coordinate with the database on-call before running `EXPLAIN ANALYZE` on a large write or read.

## Investigation steps

1. Capture normalized SQL, bind values, call rate, p50/p95/p99, rows returned, and time window. Check whether latency is database execution or pool wait time.
2. Inspect `pg_stat_statements` deltas over the alert window; use `EXPLAIN (ANALYZE, BUFFERS, SETTINGS)` with representative bind values. `ANALYZE` executes the statement: never run it on a mutating query in production.
3. Look for sequential scans on selective predicates, nested loops with unexpectedly large inner row counts, sort/hash spills, excessive rows removed by filters, and stale estimates. Check locks and wait events before changing the plan.
4. If estimates are stale, run `ANALYZE` on the affected table in coordination with the on-call. If skew is material, consider a targeted extended statistic before an index.
5. Re-test with the same parameter distribution and concurrency. Record before/after plans and p95. Roll back an index if it increases write latency or storage without meeting the query target.

## Indexing rules

- Index columns used in selective equality and join predicates first; for a multicolumn B-tree, place equality keys before range/order keys. Match the index order to the query's filter and sort requirements.
- Prefer a partial index when the query consistently selects a small, stable subset, such as captured payments. The query predicate must imply the partial-index predicate for PostgreSQL to use it.
- Use `INCLUDE` only for a small set of projected columns when an index-only scan is demonstrated and visibility-map coverage supports it. Included columns do not participate in search ordering.
- Do not index every foreign key by reflex, low-cardinality status columns alone, or columns rarely used in filters. Measure write overhead and index size; each index adds insert/update work.
- Do not wrap an indexed column in a function unless using a matching expression index. Prefer a half-open timestamp range (`ts >= $1 AND ts < $2`) to `date(ts) = $1`.
- For large tables, create indexes with `CREATE INDEX CONCURRENTLY` outside a transaction. Monitor disk space and replication lag; a failed concurrent build can leave an invalid index that must be dropped before retry.
- A new index is accepted only if the target query improves p95 by at least **30%** or meets its stated latency SLA, with no more than **10%** regression in write p95 and no more than **5%** sustained replica-lag increase.

## Escalation and closure

Page the database on-call if CPU exceeds **85% for 5 minutes**, replica lag exceeds **60 seconds**, or production query timeouts exceed **1% in 5 minutes**. Close only after the alert remains below its threshold for **15 minutes** and the change, plan, and rollback action are recorded.
