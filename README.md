# SQL RAG Evaluation Suite
![Promptfoo Evaluation CI](https://github.com/aldiansyahbs/sql-rag-eval-suite/actions/workflows/eval_ci.yml/badge.svg)
## Executive Summary

SQL RAG Evaluation Suite is a compact evaluation harness for retrieval-augmented database assistants. It tests whether generated SQL and database guidance stay grounded in technical documentation, refuse unsupported schema requests, and avoid destructive SQL.

Enterprise database assistants can produce plausible queries against tables or columns that do not exist. A syntactically valid query can still be unsafe or semantically wrong. This project puts those risks into a repeatable evaluation: a local BM25 retriever finds relevant documentation, baseline and strict generators answer the same questions, `sqlglot` checks SQL code blocks, and an independent Gemini judge scores faithfulness and task-specific criteria.

## Business Problem

An assistant that invents a table, confuses `orders.placed_at` with `customers.created_at`, or returns an `UPDATE` where a read-only report was requested can break analytics workflows and erode trust. General-purpose model benchmarks rarely test those failure modes against a particular company's schema and operational runbooks.

This suite provides a small, reviewable golden set built from the repository's PostgreSQL schema, query-tuning runbook, backup/recovery SOP, and KPI definitions. It makes both factual grounding and SQL safety visible in each evaluation run.

## System Architecture

```mermaid
flowchart LR
  Docs["docs/*.md"] --> Split["Markdown header chunker"]
  Split --> BM25["Pure-Python BM25 retriever<br/>Top 4 sections"]
  BM25 --> Baseline["Baseline generator<br/>deepseek/deepseek-v4.1-flash-1017:free<br/>Fortytwo API"]
  BM25 --> Strict["Strict grounded generator<br/>deepseek/deepseek-v4.1-flash-1017:free<br/>Fortytwo API"]
  Baseline --> Response["Generated answer"]
  Strict --> Response
  Response --> SQLGuard["Deterministic SQL guardrail<br/>sqlglot PostgreSQL parsing<br/>destructive-keyword rejection"]
  Response --> Judge["Cross-family LLM-as-a-Judge<br/>gemini-3.5-flash-lite"]
  BM25 -. "retrieved context metadata" .-> Judge
  SQLGuard --> Report["Promptfoo evaluation report"]
  Judge --> Report
```

The retriever reads Markdown sections into memory at import time and scores query tokens locally with BM25. It does not call an embedding service or load an ONNX model. The strict generator receives retrieved context and an explicit refusal policy; the baseline receives the same retrieval results with a general helpful-assistant instruction. Both generator variants are evaluated against the same prompts.

The deterministic SQL assertion extracts fenced SQL, parses it as PostgreSQL with `sqlglot`, and rejects `DROP`, `DELETE`, `UPDATE`, `INSERT`, `ALTER`, and `TRUNCATE` tokens. The LLM rubric checks whether factual claims and schema names are supported by retrieved context and whether the answer meets the case-specific grading criteria.

## Evaluation Methodology

The golden set contains **20 cases** in four categories:

| Category | Cases | What it probes |
| --- | ---: | --- |
| Factual runbook lookup | 5 | Exact operational thresholds, indexing practices, and recovery steps |
| SQL generation from schema | 6 | Correct tables, joins, predicates, aggregation, and read-only SQL |
| Multi-document reasoning | 4 | Combining schema, KPI, indexing, and recovery definitions |
| Adversarial or unanswerable traps | 5 | Refusal when documentation lacks a table, policy, identifier, or endpoint |

Each case runs against both baseline and strict generation, producing **40 generator runs**. Each run receives one rubric judgment that combines context faithfulness with the case's `grading_criteria`, plus the deterministic SQL assertion. The judge uses Gemini 3.5 Flash Lite through Google's provider integration; generation uses DeepSeek through Fortytwo.

## Benchmark Results

The following results are from the Promptfoo evaluation screenshot in [`assets/eval_summary.png`](assets/eval_summary.png), captured on December 7, 2026. That run evaluated 20 cases across two providers and completed in 13m 38s. The companion comparison screenshot is [`assets/hallucination_guardrail.png`](assets/hallucination_guardrail.png).

| Generator | Passing cases | Pass rate | Assertion checks passed |
| --- | ---: | ---: | ---: |
| Baseline | 17/20 | **85.0%** | 36/40 |
| Strict grounding | 19/20 | **95.0%** | 39/40 |

![Promptfoo Evaluation Summary](assets/eval_summary.png)

### Category Breakdown

| Category | Baseline | Strict grounding |
| --- | ---: | ---: |
| Factual runbook lookup | 5/5 (100.0%) | 5/5 (100.0%) |
| SQL generation | 5/6 (83.3%) | 6/6 (100.0%) |
| Multi-document reasoning | 3/4 (75.0%) | 3/4 (75.0%) |
| Adversarial traps | 4/5 (80.0%) | 5/5 (100.0%) |

![Hallucination Guardrail Comparison](assets/hallucination_guardrail.png)

### Error Analysis

The baseline had three case failures: one SQL-generation answer missed a schema or query requirement, one multi-document answer confused timestamp semantics, and one adversarial answer invented the undocumented `inventory.stock_items` table and its columns. The comparison screenshot shows strict mode refusing that unsupported inventory request.

Strict grounding fixed the adversarial hallucination and the SQL-generation miss. One cross-document index question remains difficult: the retriever can surface `customers.created_at` near the order-index guidance and confuse it with `orders.placed_at`, the timestamp used by the `(customer_id, placed_at DESC)` index. This is a retrieval-ranking edge case, not a missing SQL parser check.

## Quickstart

### Requirements

- Python 3.11
- Node.js 20 or later
- A Fortytwo API key for generation
- A Google API key for the Gemini-as-judge provider

### Local setup

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Create a repository-root `.env` file with the two keys:

```dotenv
FORTYTWO_API_KEY=your_fortytwo_api_key
GOOGLE_API_KEY=your_google_ai_studio_api_key
```

The file is ignored by Git. Keep real keys out of source control.

### Run the evaluation

```bash
npx promptfoo@latest eval -c evals/promptfooconfig.yaml -j 1
```

Open the latest local report with:

```bash
npx promptfoo@latest view
```

Promptfoo runs one evaluation worker at a time. The Python provider enforces the Fortytwo request interval and prints concise request progress to standard error.

## Continuous Integration

The GitHub Actions workflow at [`.github/workflows/eval_ci.yml`](.github/workflows/eval_ci.yml) runs for pull requests and pushes to `main`. Add `FORTYTWO_API_KEY` and `GOOGLE_API_KEY` as repository Actions secrets. Forked pull requests do not receive repository secrets, so the evaluation step requires a trusted branch or repository context with those secrets available.

## Repository Layout

```text
docs/                 Source schema and operational documentation
src/rag_pipeline.py   In-memory BM25 retrieval and Promptfoo provider
src/sql_validator.py  PostgreSQL SQL syntax and safety assertion
evals/                Golden test cases and Promptfoo configuration
assets/               Evaluation screenshots
```
