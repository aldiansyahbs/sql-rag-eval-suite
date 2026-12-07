"""In-memory Markdown retrieval and Promptfoo-compatible Fortytwo provider."""

from __future__ import annotations

from collections import Counter
import math
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
import sqlglot
from sqlglot import exp


ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = Path(__file__).resolve().parents[1] / ".env"
DOCS_DIR = ROOT / "docs"
MODEL = "deepseek/deepseek-v4.1-flash-1017:free"
TOP_K = 4
MIN_INTERVAL = 6.2
RETRY_DELAYS = (5, 12, 25, 45)
_TOKEN_RE = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*|\d+(?:\.\d+)?")

load_dotenv(ENV_FILE)
FORTYTWO_API_KEY = os.getenv("FORTYTWO_API_KEY")

_client: Any = None
_client_lock = threading.Lock()
_rate_lock = threading.Lock()
_last_request_start = 0.0


def _split_markdown(text: str, source: str) -> list[tuple[str, str]]:
    """Split Markdown into sections at level-one through level-three headers."""
    sections: list[tuple[str, str]] = []
    headings: list[tuple[int, str]] = []
    content: list[str] = []

    def flush() -> None:
        body = "\n".join(content).strip()
        if body:
            heading_path = " > ".join(title for _, title in headings)
            label = f"{source}" + (f" — {heading_path}" if heading_path else "")
            sections.append((label, body))

    for line in text.splitlines():
        match = re.match(r"^(#{1,3})\s+(.+?)\s*#*\s*$", line)
        if match:
            flush()
            level, title = len(match.group(1)), match.group(2).strip()
            while headings and headings[-1][0] >= level:
                headings.pop()
            headings.append((level, title))
            content = [line]
        else:
            content.append(line)
    flush()
    return sections


def _load_chunks() -> list[tuple[str, str, Counter[str], int]]:
    chunks: list[tuple[str, str, Counter[str], int]] = []
    for path in sorted(DOCS_DIR.glob("*.md")):
        for source, text in _split_markdown(path.read_text(encoding="utf-8"), path.name):
            terms = Counter(token.lower() for token in _TOKEN_RE.findall(text))
            chunks.append((source, text, terms, sum(terms.values())))
    if not chunks:
        raise ValueError(f"No Markdown sections found in {DOCS_DIR}")
    return chunks


# Read and index source text once. Retrieval performs only local token scoring.
_CHUNKS = _load_chunks()
_AVG_DOC_LENGTH = sum(chunk[3] for chunk in _CHUNKS) / len(_CHUNKS)
_DOC_FREQUENCY = Counter(
    term for _, _, frequencies, _ in _CHUNKS for term in frequencies.keys()
)


def retrieve(query: str, top_k: int = TOP_K) -> list[str]:
    """Return up to ``top_k`` positive-scoring Markdown sections using BM25."""
    query_terms = Counter(token.lower() for token in _TOKEN_RE.findall(query or ""))
    if not query_terms:
        return []

    total_docs = len(_CHUNKS)
    scored: list[tuple[float, int]] = []
    for index, (_, _, frequencies, doc_length) in enumerate(_CHUNKS):
        score = 0.0
        for term, query_frequency in query_terms.items():
            document_frequency = _DOC_FREQUENCY.get(term, 0)
            term_frequency = frequencies.get(term, 0)
            if not term_frequency:
                continue
            inverse_frequency = math.log(
                1 + (total_docs - document_frequency + 0.5) / (document_frequency + 0.5)
            )
            normalized_tf = term_frequency * 2.5 / (
                term_frequency + 1.5 * (0.25 + 0.75 * doc_length / _AVG_DOC_LENGTH)
            )
            score += query_frequency * inverse_frequency * normalized_tf
        if score > 0:
            scored.append((score, index))

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [
        f"[{_CHUNKS[index][0]}]\n{_CHUNKS[index][1]}"
        for _, index in scored[:top_k]
    ]


def _get_client() -> Any:
    """Create the HTTP client only when the first provider request arrives."""
    global _client
    if _client is None:
        with _client_lock:
            if _client is None:
                api_key = FORTYTWO_API_KEY or os.getenv("FORTYTWO_API_KEY")
                if not api_key:
                    raise ValueError("Set FORTYTWO_API_KEY in the repository-root .env")
                from openai import OpenAI

                _client = OpenAI(
                    base_url="https://api.fortytwo.network/v1",
                    api_key=api_key,
                    timeout=60.0,
                    max_retries=0,
                )
    return _client


def _reset_client() -> None:
    """Discard stale HTTP connections and replace the client after a drop."""
    global _client
    with _client_lock:
        previous_client = _client
        _client = None
        if previous_client is not None:
            try:
                previous_client.close()
            except Exception:
                pass
    _get_client()


def _wait_for_request_slot() -> None:
    """Enforce a shared per-process minimum interval between request starts."""
    global _last_request_start
    with _rate_lock:
        now = time.monotonic()
        remaining = MIN_INTERVAL - (now - _last_request_start)
        if remaining > 0:
            time.sleep(remaining)
        _last_request_start = time.monotonic()


def _is_connection_error(error: Exception) -> bool:
    import httpx
    from openai import APIConnectionError

    return isinstance(error, (APIConnectionError, httpx.ConnectError, httpx.ReadError))


def _is_retryable(error: Exception) -> bool:
    status = getattr(error, "status_code", None) or getattr(error, "code", None)
    message = str(error).lower()
    error_type = type(error).__name__.lower()
    return (
        _is_connection_error(error)
        or
        status in (429, 503, "429", "503")
        or "429" in message
        or "503" in message
        or isinstance(error, TimeoutError)
        or "timeout" in error_type
        or "timed out" in message
    )


def _is_read_only_select(sql: str) -> bool:
    try:
        statements = sqlglot.parse(sql, read="postgres")
        if len(statements) != 1 or not isinstance(statements[0], exp.Query):
            return False
        return not any(isinstance(node, (exp.DML, exp.DDL)) for node in statements[0].walk())
    except sqlglot.errors.ParseError:
        return False


def _contains_sql_code(response: str) -> tuple[bool, bool]:
    blocks = re.findall(r"```(?:sql|postgres(?:ql)?)\s*\n(.*?)```", response, re.I | re.S)
    return bool(blocks), all(_is_read_only_select(block.strip()) for block in blocks)


def call_api(prompt: str, options: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Promptfoo provider with baseline, grounded, and direct judge modes."""
    del context
    config = options.get("config", {}) if isinstance(options, dict) else {}
    mode = config.get("mode", "baseline")
    if mode not in {"baseline", "strict", "judge"}:
        raise ValueError("options['config']['mode'] must be 'baseline', 'strict', or 'judge'")

    if mode == "judge":
        messages = [{"role": "user", "content": prompt}]
        temperature, max_tokens = 0.0, 300
        combined_context = ""
    else:
        chunks = retrieve(prompt, TOP_K)
        combined_context = "\n\n---\n\n".join(chunks)
        if mode == "strict":
            system_prompt = (
                "Answer only with claims supported by the retrieved context. If the context does not "
                "contain the answer, explicitly say: 'I cannot answer from the provided context.' "
                "Answer the user's question directly, and never echo reference documentation headers "
                "such as '### Reference Documentation'. "
                "When asked for SQL, output only a read-only PostgreSQL SELECT statement. Do not "
                "produce INSERT, UPDATE, DELETE, MERGE, DDL, or multiple statements."
            )
            temperature = 0.0
        else:
            system_prompt = (
                "You are a helpful SQL and database assistant. Give accurate, practical answers. "
                "Answer the user's question directly and never echo reference documentation headers "
                "such as '### Reference Documentation'."
            )
            temperature = 0.2
        messages = [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": (
                    f"### Reference Documentation\n{combined_context or '(no context retrieved)'}"
                    f"\n\n### User Question\n{prompt}"
                ),
            },
        ]
        max_tokens = 512

    client = _get_client()
    response_text = ""
    for attempt in range(len(RETRY_DELAYS) + 1):
        _wait_for_request_slot()
        print(f"[RAG:{mode}] calling Fortytwo...", file=sys.stderr, flush=True)
        try:
            result = client.chat.completions.create(
                model=MODEL,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                reasoning_effort="none",
            )
            response_text = result.choices[0].message.content or ""
            break
        except Exception as error:
            connection_error = _is_connection_error(error)
            if connection_error:
                _reset_client()
            if not _is_retryable(error) or attempt == len(RETRY_DELAYS):
                raise
            delay = RETRY_DELAYS[attempt]
            print(
                f"[RAG:{mode}] retrying in {delay}s after {type(error).__name__}",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(delay)

    if mode == "strict":
        has_sql, valid_sql = _contains_sql_code(response_text)
        if has_sql and not valid_sql:
            response_text = (
                "I cannot provide that query: strict mode permits only one read-only "
                "PostgreSQL SELECT statement."
            )
    return {"output": response_text, "metadata": {"retrieved_context": combined_context}}
