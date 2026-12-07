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
GEMINI_MODEL = "gemini-3.5-flash-lite"
TOP_K = 4
MIN_INTERVAL = 4.2
FORTYTWO_MIN_INTERVAL = 6.2
RETRY_DELAYS = (5, 12, 25, 45)
_TOKEN_RE = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*|\d+(?:\.\d+)?")

load_dotenv(ENV_FILE)
FORTYTWO_API_KEY = os.getenv("FORTYTWO_API_KEY")

_client: Any = None
_gemini_client: Any = None
_client_lock = threading.Lock()
_rate_lock = threading.Lock()
_last_request_start = {"fortytwo": 0.0, "gemini": 0.0}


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


def _get_gemini_client() -> Any:
    """Create the Gemini client only when Gemini is selected for generation."""
    global _gemini_client
    if _gemini_client is None:
        with _client_lock:
            if _gemini_client is None:
                api_key = os.getenv("GOOGLE_API_KEY")
                if not api_key:
                    raise ValueError("Set GOOGLE_API_KEY to use RAG_PROVIDER=gemini")
                from google import genai

                _gemini_client = genai.Client(api_key=api_key)
    return _gemini_client


def _reset_client() -> None:
    """Discard stale HTTP connections so the next retry creates a fresh client."""
    global _client
    with _client_lock:
        previous_client = _client
        _client = None
        if previous_client is not None:
            try:
                previous_client.close()
            except Exception:
                pass


def _wait_for_request_slot(provider: str) -> None:
    """Enforce a per-provider minimum interval between request starts."""
    with _rate_lock:
        now = time.monotonic()
        interval = MIN_INTERVAL if provider == "gemini" else FORTYTWO_MIN_INTERVAL
        remaining = interval - (now - _last_request_start[provider])
        if remaining > 0:
            time.sleep(remaining)
        _last_request_start[provider] = time.monotonic()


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
    rag_provider = os.getenv("RAG_PROVIDER", "fortytwo").strip().lower()
    if rag_provider not in {"fortytwo", "gemini"}:
        raise ValueError("RAG_PROVIDER must be 'fortytwo' or 'gemini'")
    if mode not in {"baseline", "strict", "judge"}:
        raise ValueError("options['config']['mode'] must be 'baseline', 'strict', or 'judge'")

    system_prompt = None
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

    if rag_provider == "gemini":
        from google.genai import types

        gemini_client = _get_gemini_client()
        generation_config = types.GenerateContentConfig(
            temperature=temperature,
            max_output_tokens=max_tokens,
            system_instruction=system_prompt,
        )
        user_content = prompt if mode == "judge" else messages[-1]["content"]
        gemini_retry_delays = (15, 30, 45, 60)
        for attempt in range(len(gemini_retry_delays) + 1):
            _wait_for_request_slot("gemini")
            print(f"[RAG:{mode}] calling Gemini...", file=sys.stderr, flush=True)
            try:
                result = gemini_client.models.generate_content(
                    model=GEMINI_MODEL,
                    contents=user_content,
                    config=generation_config,
                )
                response_text = result.text or ""
                break
            except Exception as error:
                message = str(error).upper()
                retryable = any(
                    marker in message
                    for marker in ("429", "RESOURCE_EXHAUSTED", "503")
                )
                if not retryable or attempt == len(gemini_retry_delays):
                    raise
                delay = gemini_retry_delays[attempt]
                print(
                    f"[RAG:{mode}] Gemini retry in {delay}s after {type(error).__name__}",
                    file=sys.stderr,
                    flush=True,
                )
                time.sleep(delay)
    else:
        from openai import (
            APIConnectionError,
            APITimeoutError,
            InternalServerError,
            RateLimitError,
        )

        retryable_errors = (
            APIConnectionError,
            APITimeoutError,
            RateLimitError,
            InternalServerError,
            OSError,
        )
        for attempt in range(len(RETRY_DELAYS) + 1):
            _wait_for_request_slot("fortytwo")
            print(f"[RAG:{mode}] calling Fortytwo...", file=sys.stderr, flush=True)
            try:
                client = _get_client()
                result = client.chat.completions.create(
                    model=MODEL,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    reasoning_effort="none",
                )
                response_text = result.choices[0].message.content or ""
                break
            except retryable_errors as error:
                if isinstance(error, (APIConnectionError, OSError)):
                    _reset_client()
                if attempt == len(RETRY_DELAYS):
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
