"""
LLM client wrapper — extracted from agent.py.
Handles HTTP transport, streaming, retries, and provider routing.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import time
from collections.abc import Callable

import httpx

from .cline_credit import record_cline_credit_exhausted
from .context_manager import ContextManager
from .effort import get_effort

# Models whose thinking mode makes function-call thought signatures mandatory
_GEMINI_THINKING_RE = re.compile(r"gemini-[3-9]|thinking", re.IGNORECASE)


def _gateway_error_text(error) -> str:
    """Format a gateway error payload as '[API Error: <code>] <detail>'.

    Gateways (api.cline.bot in particular) can deliver a failure INSIDE an
    HTTP 200 response — an SSE {"error": …} event or a plain error body —
    when the upstream model id is dead. The detail usually embeds the
    upstream HTTP status ("… request failed with status 404: …"); surface
    it as the code so the agent loop's [API Error] handling (including its
    model auto-rotation) sees the real failure instead of an empty reply.
    """
    if isinstance(error, dict):
        detail = str(error.get("message") or error.get("code") or "").strip()
        raw = json.dumps(error, default=str)
        if not detail:
            detail = raw[:300]
    else:
        detail = str(error or "").strip()
        raw = detail
    match = re.search(r"status (\d{3})", raw) or re.search(r"\b([45]\d{2})\b", raw)
    code = match.group(1) if match else ""
    if not code and isinstance(error, dict):
        code = str(error.get("code") or "").strip()
    return f"[API Error: {code or 'stream'}] {detail[:300]}"


# Whitelist of JSON-schema keys Gemini function declarations accept
_SCHEMA_KEYS = {
    "type",
    "description",
    "enum",
    "items",
    "properties",
    "required",
    "format",
    "nullable",
    "minimum",
    "maximum",
}


class LLMClient:
    """Handles LLM API calls with streaming, retry, and backoff.

    Extracted from agent.py's _call_llm, _call_llm_nonstreaming, and _post_with_retry.
    Uses ContextManager for message compaction.
    """

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        temperature: float = 0.0,
        max_tokens: int = 8192,
        timeout_sec: int = 120,
        max_retries: int = 2,
        base_delay: float = 1.0,
        retry_time_cap: float = 120.0,
        context_manager: ContextManager | None = None,
        token_resolver: Callable[[], str | None] | None = None,
        provider: str | None = None,
    ):
        self.api_key = api_key
        self.base_url = base_url
        self.model = model
        # Provider id serving this client (10.5: recorded on every success
        # as the last-known-working pair + live active pair; "" = unknown).
        self.provider = provider or ""
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout_sec = timeout_sec
        self.max_retries = max_retries
        self.base_delay = base_delay
        # Total wall-clock budget for all retries of one call (9.7, minimax
        # port: classified retry). Once exceeded, no further retry is started.
        self.retry_time_cap = retry_time_cap
        self.retryable_codes = {429, *range(500, 600)}
        # Fail fast on these — retrying never helps (bad request / bad key).
        self.fatal_codes = {400, 401, 403}
        self.context_manager = context_manager or ContextManager()
        # Optional callable that returns a fresh bearer token before each
        # request. Wired in for providers whose auth is backed by a live
        # session (e.g. ClinePass -> Cline CLI WorkOS token) so that a token
        # refreshed since startup actually gets used instead of the stale one.
        self.token_resolver = token_resolver
        # Provider id for the last-working memory (core/last_working.py).
        # Derived from the base URL when not given explicitly.
        if provider:
            self._provider_id = provider.lower().strip()
        else:
            try:
                from .providers import provider_id_for_base_url

                self._provider_id = provider_id_for_base_url(base_url) or ""
            except Exception:
                self._provider_id = ""
        # Stable per-client conversation id for OpenCode Go. Go requires a
        # session header so it can route/cache; one id per agent session is
        # exactly the "stable session ID for each conversation" it asks for.
        self._session_id = secrets.token_hex(16)

    def _note_success(self) -> None:
        """Record this provider+model as last-known-working. Never raises.

        Called after any API call that actually served a response, so the
        HQ Models view, ``lucky-code providers``, and the free rotation can
        prefer the pair with evidence it worked.
        """
        try:
            from .last_working import record_last_working_model

            if self._provider_id:
                record_last_working_model(self._provider_id, self.model)
        except Exception:
            pass

    def _record_success(self) -> None:
        """Record this pair as last-known-working + the live active pair.

        10.5: called on every successful LLM response so rotation, the
        health snapshot, and the status surfaces all reflect the pair that
        provably answered. Never raises; a no-op when the provider id is
        unknown (probes and legacy constructions).
        """
        try:
            provider = (self.provider or "").strip()
            model = (self.model or "").strip()
            if not provider or not model:
                return
            from core.free_rotation import set_active_pair
            from core.last_working import record_last_working

            set_active_pair(provider, model)
            record_last_working(provider, model)
        except Exception:
            pass

    def _auth_token(self) -> str:
        """Resolve the bearer token to use for this request."""
        if self.token_resolver is not None:
            try:
                fresh = (self.token_resolver() or "").strip()
                if fresh:
                    self.api_key = fresh
            except Exception:
                pass  # fall back to whatever key we already have
        return (self.api_key or "").strip()

    def _is_opencode_go(self) -> bool:
        """True for the OpenCode Go subscription gateway."""
        return self._provider_id == "opencode-go" or "opencode.ai/inference/go" in (
            self.base_url or ""
        )

    def _request_headers(self) -> dict[str, str]:
        """Common JSON + auth headers, plus OpenCode Go's client identity.

        OpenCode Go asks clients to identify themselves with a real
        User-Agent and a stable ``x-opencode-session`` per conversation;
        requests without a session id can't use Go models.
        """
        headers = {"Content-Type": "application/json"}
        _k = self._auth_token()
        if _k:
            headers["Authorization"] = f"Bearer {_k}"
        if self._is_opencode_go():
            headers["User-Agent"] = "LuckyD-Code/11.2"
            headers["x-opencode-session"] = self._session_id
        return headers

    def _retry_allowed(self, attempt: int, started_at: float | None) -> bool:
        """True if another retry attempt may start.

        Classified retry (9.7, minimax port): attempts remain AND the total
        retry wall-clock budget (``retry_time_cap``, default 120s) is not
        exceeded. Fatal codes (400/401/403) never reach this — they fail fast
        because they are not in ``retryable_codes``. ``started_at=None``
        means a fresh budget.
        """
        if started_at is None:
            started_at = time.monotonic()
        return attempt < self.max_retries and (time.monotonic() - started_at) < (
            self.retry_time_cap
        )

    def _retry_delay(self, resp, attempt: int) -> float:
        """Seconds to wait before retrying a retryable HTTP error.

        Honors the server's ``Retry-After`` header (delta-seconds or HTTP
        date) when present — essential for 429 rate limits, where a fixed
        short backoff retries too soon and burns all attempts. Falls back to
        exponential backoff, capped so a single retry never hangs too long.
        """
        wait = 0.0
        if resp is not None:
            try:
                ra = (resp.headers.get("retry-after") or "").strip()
            except Exception:
                ra = ""
            if ra:
                try:
                    wait = float(ra)  # delta-seconds form
                except ValueError:
                    try:
                        from datetime import datetime, timezone
                        from email.utils import parsedate_to_datetime

                        dt = parsedate_to_datetime(ra)
                        if dt is not None:
                            wait = max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
                    except Exception:
                        wait = 0.0
        backoff = self.base_delay * (2**attempt)
        return min(max(wait, backoff), 30.0)

    # ── Native Gemini transport ────────────────────────────────────────
    # The OpenAI-compat shim at /v1beta/openai drops function-call
    # thoughtSignature fields when history is replayed, which Gemini 3+
    # thinking models reject with HTTP 400. When the base URL points at the
    # native generativelanguage API we speak its format directly and round-
    # trip signatures via the "_gcalls" sidecar on assistant messages.

    def _is_google(self) -> bool:
        return "generativelanguage.googleapis.com" in (self.base_url or "")

    def _is_anthropic(self) -> bool:
        """True for Anthropic's native Messages API (``/v1/messages``).

        Anthropic does not accept OpenAI-style ``/chat/completions`` or a
        ``Bearer`` header, so requests to it must use the native transport
        below instead of the generic OpenAI-compatible path.
        """
        return self._provider_id == "anthropic" or "api.anthropic.com" in (self.base_url or "")

    @classmethod
    def _clean_schema(cls, schema):
        """Strip JSON-schema keys Gemini doesn't accept."""
        if isinstance(schema, list):
            return [cls._clean_schema(s) for s in schema]
        if not isinstance(schema, dict):
            return schema
        out = {}
        for k, v in schema.items():
            if k not in _SCHEMA_KEYS:
                continue
            if k == "properties" and isinstance(v, dict):
                out[k] = {pk: cls._clean_schema(pv) for pk, pv in v.items()}
            elif k == "items":
                out[k] = cls._clean_schema(v)
            else:
                out[k] = v
        return out

    def _google_body(self, messages: list[dict], tools: list[dict] | None = None) -> dict:
        """Convert OpenAI-style message history to native Gemini contents."""
        # Map tool_call_id -> function name so tool results can name their call
        id_to_name: dict[str, str] = {}
        for m in messages:
            for i, tc in enumerate(m.get("tool_calls") or []):
                f = tc.get("function", {})
                id_to_name[tc.get("id") or f"call_{i}"] = f.get("name", "")

        sys_texts: list[str] = []
        contents: list[dict] = []
        pending_responses: list[dict] = []

        def flush():
            nonlocal pending_responses
            if pending_responses:
                contents.append({"role": "user", "parts": pending_responses})
                pending_responses = []

        for m in messages:
            role = m.get("role")
            if role == "system":
                sys_texts.append(m.get("content", ""))
            elif role == "user":
                flush()
                contents.append({"role": "user", "parts": [{"text": m.get("content", "")}]})
            elif role == "assistant":
                flush()
                content = m.get("content") or ""
                gcalls = m.get("_gcalls")
                tcs = m.get("tool_calls") or []
                parts: list[dict] = []
                if content:
                    parts.append({"text": content})
                if gcalls:
                    for g in gcalls:
                        part = {"functionCall": {"name": g["name"], "args": g["args"]}}
                        if g.get("sig"):
                            part["thoughtSignature"] = g["sig"]
                        parts.append(part)
                elif tcs:
                    if _GEMINI_THINKING_RE.search(self.model or ""):
                        # Legacy history without signatures: thinking models
                        # reject bare functionCalls, so degrade to text.
                        lines = [content] if content else []
                        for tc in tcs:
                            f = tc.get("function", {})
                            lines.append(f"[Called tool {f.get('name')}({f.get('arguments', '')})]")
                        parts = [{"text": "\n".join(lines)}]
                    else:
                        for tc in tcs:
                            f = tc.get("function", {})
                            try:
                                args = json.loads(f.get("arguments") or "{}")
                            except json.JSONDecodeError:
                                args = {}
                            parts.append(
                                {"functionCall": {"name": f.get("name", ""), "args": args}}
                            )
                if parts:
                    contents.append({"role": "model", "parts": parts})
            elif role == "tool":
                name = m.get("name") or id_to_name.get(str(m.get("tool_call_id") or ""), "tool")
                pending_responses.append(
                    {
                        "functionResponse": {
                            "name": name,
                            "response": {"result": m.get("content", "")},
                        }
                    }
                )
        flush()

        body: dict = {
            "contents": contents,
            "generationConfig": {
                "temperature": self.temperature,
                "maxOutputTokens": self.max_tokens,
            },
        }
        if _GEMINI_THINKING_RE.search(self.model or ""):
            body["generationConfig"]["maxOutputTokens"] = max(self.max_tokens, 32768)
        if sys_texts:
            body["systemInstruction"] = {"parts": [{"text": "\n\n".join(sys_texts)}]}
        if tools:
            decls = []
            for t in tools:
                f = t.get("function", t)
                params = f.get("parameters") or {"type": "object", "properties": {}}
                decls.append(
                    {
                        "name": f.get("name", ""),
                        "description": f.get("description", ""),
                        "parameters": self._clean_schema(params),
                    }
                )
            body["tools"] = [{"functionDeclarations": decls}]
        return body

    async def _google_chat(
        self,
        messages: list[dict],
        tools: list[dict] | None,
        stream_callback=None,
        think_callback=None,
        stream: bool = True,
    ) -> dict | None:
        key = self._auth_token()
        base = (self.base_url or "").rstrip("/")
        verb = "streamGenerateContent?alt=sse&key=" if stream else "generateContent?key="
        url = f"{base}/models/{self.model}:{verb}{key}"
        body = self._google_body(messages, tools)

        started_at = time.monotonic()
        for attempt in range(self.max_retries + 1):
            try:
                timeout = httpx.Timeout(connect=30.0, read=self.timeout_sec, write=30.0, pool=30.0)
                text_chunks: list[str] = []
                think_chunks: list[str] = []
                calls: list[dict] = []
                usage: dict = {}
                finish = ""
                async with httpx.AsyncClient(timeout=timeout) as client:
                    if stream:
                        async with client.stream("POST", url, json=body) as resp:
                            if resp.status_code >= 400:
                                await resp.aread()
                            resp.raise_for_status()
                            async for line in resp.aiter_lines():
                                if not line.startswith("data: "):
                                    continue
                                try:
                                    chunk = json.loads(line[6:])
                                except json.JSONDecodeError:
                                    continue
                                (
                                    text_chunks,
                                    think_chunks,
                                    calls,
                                    usage,
                                    finish,
                                ) = self._google_ingest_chunk(
                                    chunk,
                                    text_chunks,
                                    think_chunks,
                                    calls,
                                    usage,
                                    finish,
                                    stream_callback,
                                    think_callback,
                                )
                    else:
                        resp = await client.post(url, json=body)
                        resp.raise_for_status()
                        data = resp.json()
                        um = data.get("usageMetadata") or {}
                        usage = {
                            "prompt_tokens": um.get("promptTokenCount", 0),
                            "completion_tokens": um.get("candidatesTokenCount", 0),
                        }
                        cands = data.get("candidates") or []
                        if cands:
                            fr = cands[0].get("finishReason")
                            if fr:
                                finish = {"STOP": "stop", "MAX_TOKENS": "length"}.get(
                                    fr, fr.lower()
                                )
                            for part in (cands[0].get("content") or {}).get("parts", []):
                                fc = part.get("functionCall")
                                if fc:
                                    calls.append(
                                        {
                                            "name": fc.get("name", ""),
                                            "args": fc.get("args") or {},
                                            "sig": part.get("thoughtSignature", ""),
                                        }
                                    )
                                    continue
                                t = part.get("text") or ""
                                if not t:
                                    continue
                                if part.get("thought"):
                                    think_chunks.append(t)
                                    if think_callback:
                                        think_callback(t)
                                else:
                                    text_chunks.append(t)
                                    if stream_callback:
                                        stream_callback(t)

                msg: dict = {"role": "assistant", "content": "".join(text_chunks)}
                if think_chunks:
                    msg["reasoning_content"] = "".join(think_chunks)
                if calls:
                    msg["_gcalls"] = calls
                    msg["tool_calls"] = [
                        {
                            "id": f"call_{i}",
                            "type": "function",
                            "function": {
                                "name": c["name"],
                                "arguments": json.dumps(c["args"]),
                            },
                        }
                        for i, c in enumerate(calls)
                    ]
                if usage:
                    msg["_usage"] = usage
                if finish:
                    msg["_finish_reason"] = finish
                self._record_success()
                return msg
            except httpx.HTTPStatusError as e:
                code = e.response.status_code
                detail = self._extract_error_detail(e.response)
                if code in self.retryable_codes and self._retry_allowed(attempt, started_at):
                    delay = self._retry_delay(e.response, attempt)
                    print(
                        f"\n  [RETRY] HTTP {code} in {delay:.1f}s "
                        f"({attempt + 2}/{self.max_retries + 1})"
                    )
                    await asyncio.sleep(delay)
                    continue
                print(f"\n  [ERR] API Error ({code}): {detail}")
                return {
                    "role": "assistant",
                    "content": f"[API Error: {code}] {detail}",
                }
            except (
                httpx.ReadError,
                httpx.RemoteProtocolError,
                httpx.ConnectError,
                httpx.ReadTimeout,
                httpx.ConnectTimeout,
            ) as e:
                if self._retry_allowed(attempt, started_at):
                    delay = self._retry_delay(None, attempt)
                    print(f"\n  [RETRY] {type(e).__name__}: {e} in {delay:.1f}s")
                    await asyncio.sleep(delay)
                    continue
                if stream:
                    print("\n  [WARN] Streaming failed — falling back to non-streaming")
                    return await self._google_chat(
                        messages, tools, None, think_callback, stream=False
                    )
                print(f"\n  [ERR] Non-streaming fallback also failed: {e}")
                return None
        return None

    def _google_ingest_chunk(
        self, chunk, text_chunks, think_chunks, calls, usage, finish, scb, tcb
    ):
        """Fold one SSE chunk into running buffers; returns the updated tuple."""
        um = chunk.get("usageMetadata") or {}
        if um:
            usage = {
                "prompt_tokens": um.get("promptTokenCount", 0),
                "completion_tokens": um.get("candidatesTokenCount", 0),
                "total_tokens": um.get("totalTokenCount", 0),
            }
        cands = chunk.get("candidates") or []
        if not cands:
            return (text_chunks, think_chunks, calls, usage, finish)
        fr = cands[0].get("finishReason")
        if fr:
            finish = {"STOP": "stop", "MAX_TOKENS": "length"}.get(fr, fr.lower())
        for part in (cands[0].get("content") or {}).get("parts", []):
            fc = part.get("functionCall")
            if fc:
                calls.append(
                    {
                        "name": fc.get("name", ""),
                        "args": fc.get("args") or {},
                        "sig": part.get("thoughtSignature", ""),
                    }
                )
                continue
            t = part.get("text") or ""
            if not t:
                continue
            if part.get("thought"):
                think_chunks.append(t)
                if tcb:
                    tcb(t)
            else:
                text_chunks.append(t)
                if scb:
                    scb(t)
        return (text_chunks, think_chunks, calls, usage, finish)

    # ── Native Anthropic transport ─────────────────────────────────────
    # Anthropic speaks /v1/messages with x-api-key auth, content blocks, and
    # a named SSE event stream -- not OpenAI /chat/completions + Bearer.
    # Without this branch the CodingAgent loop (which talks to LLMClient
    # directly, not the ProviderRouter) could never complete an Anthropic
    # turn. Mirrors the assembled-message shape returned by _read_stream.

    @staticmethod
    def _anthropic_text(content) -> str:
        """Flatten an OpenAI-style message content value to plain text."""
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: list[str] = []
            for p in content:
                if isinstance(p, str):
                    parts.append(p)
                elif isinstance(p, dict):
                    if p.get("type") == "text" or "text" in p:
                        parts.append(str(p.get("text") or ""))
                    elif isinstance(p.get("content"), str):
                        parts.append(p["content"])
            return "\n".join(x for x in parts if x)
        return "" if content is None else str(content)

    @classmethod
    def _to_anthropic_messages(cls, messages: list[dict]) -> tuple[str, list[dict]]:
        """Convert OpenAI-format history to Anthropic system + messages."""
        system_parts: list[str] = []
        claude_msgs: list[dict] = []

        def append(role: str, blocks: list[dict]) -> None:
            if not blocks:
                return
            if claude_msgs and claude_msgs[-1]["role"] == role:
                claude_msgs[-1]["content"].extend(blocks)
            else:
                claude_msgs.append({"role": role, "content": list(blocks)})

        for m in messages:
            if not isinstance(m, dict):
                continue
            role = m.get("role", "")
            content = m.get("content", "")
            if role == "system":
                text = cls._anthropic_text(content).strip()
                if text:
                    system_parts.append(text)
            elif role == "tool":
                append(
                    "user",
                    [
                        {
                            "type": "tool_result",
                            "tool_use_id": m.get("tool_call_id", ""),
                            "content": cls._anthropic_text(content) or "ok",
                        }
                    ],
                )
            elif role == "assistant":
                blocks: list[dict] = []
                text = cls._anthropic_text(content)
                if text:
                    blocks.append({"type": "text", "text": text})
                for tc in m.get("tool_calls") or []:
                    if not isinstance(tc, dict):
                        continue
                    fn = tc.get("function") or {}
                    raw_args = fn.get("arguments", "{}")
                    try:
                        args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                        if not isinstance(args, dict):
                            args = {"value": args}
                    except (ValueError, TypeError):
                        args = {}
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": tc.get("id") or f"toolu_{len(blocks)}",
                            "name": fn.get("name", ""),
                            "input": args,
                        }
                    )
                append("assistant", blocks)
            else:
                text = cls._anthropic_text(content)
                if text:
                    append("user", [{"type": "text", "text": text}])
        return "\n\n".join(system_parts), claude_msgs

    @staticmethod
    def _to_anthropic_tools(tools: list[dict] | None) -> list[dict]:
        out: list[dict] = []
        for t in tools or []:
            if not isinstance(t, dict):
                continue
            fn = t.get("function", t)
            if not isinstance(fn, dict) or not fn.get("name"):
                continue
            out.append(
                {
                    "name": fn.get("name", ""),
                    "description": fn.get("description", ""),
                    "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
                }
            )
        return out

    @staticmethod
    def _anthropic_finish_reason(stop_reason: str) -> str:
        return {
            "end_turn": "stop",
            "stop_sequence": "stop",
            "tool_use": "tool_calls",
            "max_tokens": "length",
        }.get(stop_reason or "", stop_reason or "")

    def _anthropic_headers(self) -> dict[str, str]:
        return {
            "x-api-key": self._auth_token(),
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }

    async def _read_anthropic_stream(self, resp, stream_callback, think_callback) -> dict:
        """Assemble an assistant message from Anthropic SSE events."""
        text_chunks: list[str] = []
        think_chunks: list[str] = []
        calls: list[dict] = []
        usage_in = 0
        usage_out = 0
        finish = ""
        stream_error = None
        async for line in resp.aiter_lines():
            if not line or not line.startswith("data: "):
                continue
            payload = line[6:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                ev = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if not isinstance(ev, dict):
                continue
            et = ev.get("type", "")
            if et == "message_start":
                u = (ev.get("message") or {}).get("usage") or {}
                usage_in = int(u.get("input_tokens") or 0)
                usage_out = int(u.get("output_tokens") or 0)
            elif et == "content_block_start":
                idx = ev.get("index", len(calls))
                block = ev.get("content_block") or {}
                bt = block.get("type")
                if bt == "tool_use":
                    calls.append(
                        {
                            "index": idx,
                            "id": block.get("id", ""),
                            "name": block.get("name", ""),
                            "args": "",
                            "input": block.get("input") or {},
                        }
                    )
                elif bt == "text":
                    t = block.get("text") or ""
                    if t:
                        text_chunks.append(t)
                        if stream_callback:
                            stream_callback(t)
                elif bt == "thinking":
                    t = block.get("thinking") or ""
                    if t:
                        think_chunks.append(t)
                        if think_callback:
                            think_callback(t)
            elif et == "content_block_delta":
                delta = ev.get("delta") or {}
                dt = delta.get("type")
                if dt == "text_delta":
                    t = delta.get("text") or ""
                    if t:
                        text_chunks.append(t)
                        if stream_callback:
                            stream_callback(t)
                elif dt == "thinking_delta":
                    t = delta.get("thinking") or ""
                    if t:
                        think_chunks.append(t)
                        if think_callback:
                            think_callback(t)
                elif dt == "input_json_delta":
                    partial = delta.get("partial_json") or ""
                    idx = ev.get("index")
                    target = next((c for c in calls if c["index"] == idx), None)
                    if target is None and calls:
                        target = calls[-1]
                    if target is not None:
                        target["args"] += partial
            elif et == "message_delta":
                d = ev.get("delta") or {}
                if d.get("stop_reason"):
                    finish = d["stop_reason"]
                u = ev.get("usage") or {}
                if u.get("output_tokens") is not None:
                    usage_out = int(u.get("output_tokens") or 0)
                if u.get("input_tokens") is not None:
                    usage_in = int(u.get("input_tokens") or usage_in)
            elif et == "message_stop":
                break
            elif et == "error":
                stream_error = ev.get("error") or ev
        if stream_error is not None and not text_chunks and not think_chunks and not calls:
            return {"role": "assistant", "content": _gateway_error_text(stream_error)}
        msg: dict = {"role": "assistant", "content": "".join(text_chunks)}
        if think_chunks:
            msg["reasoning_content"] = "".join(think_chunks)
        if calls:
            msg["tool_calls"] = []
            for c in calls:
                args = c["args"] or (json.dumps(c["input"]) if c["input"] else "{}")
                msg["tool_calls"].append(
                    {
                        "id": c["id"] or f"toolu_{c['index']}",
                        "type": "function",
                        "function": {"name": c["name"], "arguments": args},
                    }
                )
        if usage_in or usage_out:
            msg["_usage"] = {
                "prompt_tokens": usage_in,
                "completion_tokens": usage_out,
                "total_tokens": usage_in + usage_out,
            }
        if finish:
            msg["_finish_reason"] = self._anthropic_finish_reason(finish)
        return msg

    def _parse_anthropic_response(self, data: dict, stream_callback, think_callback) -> dict:
        """Assemble an assistant message from a non-streaming response."""
        texts: list[str] = []
        thinks: list[str] = []
        tool_calls: list[dict] = []
        for block in data.get("content", []) or []:
            if not isinstance(block, dict):
                continue
            bt = block.get("type")
            if bt == "text":
                t = block.get("text", "")
                if t:
                    texts.append(t)
                    if stream_callback:
                        stream_callback(t)
            elif bt == "thinking":
                t = block.get("thinking", "")
                if t:
                    thinks.append(t)
                    if think_callback:
                        think_callback(t)
            elif bt == "tool_use":
                tool_calls.append(
                    {
                        "id": block.get("id", ""),
                        "type": "function",
                        "function": {
                            "name": block.get("name", ""),
                            "arguments": json.dumps(block.get("input") or {}),
                        },
                    }
                )
        msg: dict = {"role": "assistant", "content": "".join(texts)}
        if thinks:
            msg["reasoning_content"] = "".join(thinks)
        if tool_calls:
            msg["tool_calls"] = tool_calls
        u = data.get("usage") or {}
        if u:
            usage_in = int(u.get("input_tokens") or 0)
            usage_out = int(u.get("output_tokens") or 0)
            msg["_usage"] = {
                "prompt_tokens": usage_in,
                "completion_tokens": usage_out,
                "total_tokens": usage_in + usage_out,
            }
        stop_reason = data.get("stop_reason") or ""
        if stop_reason:
            msg["_finish_reason"] = self._anthropic_finish_reason(stop_reason)
        return msg

    async def _anthropic_chat(
        self,
        messages: list[dict],
        tools: list[dict] | None,
        stream_callback=None,
        think_callback=None,
        stream: bool = True,
    ) -> dict | None:
        """Native Anthropic /messages call with streaming + retry."""
        headers = self._anthropic_headers()
        base = (self.base_url or "https://api.anthropic.com/v1").rstrip("/")
        url = f"{base}/messages"
        system, claude_msgs = self._to_anthropic_messages(messages)
        body: dict = {
            "model": self.model,
            "messages": claude_msgs,
            "max_tokens": self.max_tokens or 8192,
            "temperature": self.temperature,
            "stream": bool(stream),
        }
        if system:
            body["system"] = system
        anthropic_tools = self._to_anthropic_tools(tools)
        if anthropic_tools:
            body["tools"] = anthropic_tools

        started_at = time.monotonic()
        for attempt in range(self.max_retries + 1):
            try:
                timeout = httpx.Timeout(connect=30.0, read=self.timeout_sec, write=30.0, pool=30.0)
                async with httpx.AsyncClient(timeout=timeout) as client:
                    if stream:
                        async with client.stream("POST", url, headers=headers, json=body) as resp:
                            if resp.status_code >= 400:
                                await resp.aread()
                            resp.raise_for_status()
                            msg = await self._read_anthropic_stream(
                                resp, stream_callback, think_callback
                            )
                    else:
                        resp = await client.post(url, headers=headers, json=body)
                        resp.raise_for_status()
                        msg = self._parse_anthropic_response(
                            resp.json(), stream_callback, think_callback
                        )
                if not str((msg or {}).get("content", "")).startswith("[API Error:"):
                    self._note_success()
                    self._record_success()
                return msg
            except httpx.HTTPStatusError as e:
                code = e.response.status_code
                detail = self._extract_error_detail(e.response)
                if code in self.retryable_codes and self._retry_allowed(attempt, started_at):
                    delay = self._retry_delay(e.response, attempt)
                    print(
                        f"\n  [RETRY] HTTP {code} in {delay:.1f}s "
                        f"({attempt + 2}/{self.max_retries + 1})"
                    )
                    await asyncio.sleep(delay)
                    continue
                print(f"\n  [ERR] API Error ({code}): {detail}")
                return {
                    "role": "assistant",
                    "content": f"[API Error: {code}] {detail}",
                }
            except (
                httpx.ReadError,
                httpx.RemoteProtocolError,
                httpx.ConnectError,
                httpx.ReadTimeout,
                httpx.ConnectTimeout,
            ) as e:
                if self._retry_allowed(attempt, started_at):
                    delay = self._retry_delay(None, attempt)
                    print(f"\n  [RETRY] {type(e).__name__}: {e} in {delay:.1f}s")
                    await asyncio.sleep(delay)
                    continue
                if stream:
                    print("\n  [WARN] Anthropic streaming failed — falling back to non-streaming")
                    return await self._anthropic_chat(
                        messages, tools, None, think_callback, stream=False
                    )
                print(f"\n  [ERR] Non-streaming fallback also failed: {e}")
                return None
        return None

    async def chat_stream(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        stream_callback: Callable[[str], None] | None = None,
        think_callback: Callable[[str], None] | None = None,
    ) -> dict | None:
        """Streaming LLM call. Returns the assembled assistant message."""
        if self._is_google():
            return await self._google_chat(messages, tools, stream_callback, think_callback)
        if self._is_anthropic():
            return await self._anthropic_chat(messages, tools, stream_callback, think_callback)
        url = f"{self.base_url}/chat/completions"
        headers = self._request_headers()

        messages = await self.context_manager.compact(messages)
        payload = self._build_payload(messages, tools, stream=True)
        self._log_payload_size(payload)

        started_at = time.monotonic()
        for attempt in range(self.max_retries + 1):
            try:
                return await self._try_stream(
                    payload,
                    url,
                    headers,
                    attempt,
                    stream_callback,
                    think_callback,
                    started_at,
                )
            except httpx.HTTPStatusError as e:
                result = self._handle_http_error(e, attempt, started_at)
                if result is not None:
                    return result
            except (
                httpx.ReadError,
                httpx.RemoteProtocolError,
                httpx.ConnectError,
                httpx.ReadTimeout,
                httpx.ConnectTimeout,
            ) as e:
                if self._retry_allowed(attempt, started_at):
                    delay = self._retry_delay(None, attempt)
                    print(
                        f"\n  [RETRY] {type(e).__name__}: {e} in {delay:.1f}s ({attempt + 2}/{self.max_retries + 1})"
                    )
                    await asyncio.sleep(delay)
                else:
                    print(f"\n  [WARN] Streaming failed after {self.max_retries + 1} attempts")
                    return await self.chat_nonstreaming(
                        messages, tools, stream_callback, think_callback
                    )

        return await self.chat_nonstreaming(messages, tools, stream_callback, think_callback)

    def _build_payload(
        self, messages: list[dict], tools: list[dict] | None = None, stream: bool = True
    ) -> dict:
        """Build the API request payload."""
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "stream": stream,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        # Omit stream_options on free / non-standard OpenAI endpoints to prevent HTTP 400
        if stream and not (self.model.endswith("-free") or "free" in self.model.lower()):
            payload["stream_options"] = {"include_usage": True}
        if ("pro" in self.model.lower() or "reasoner" in self.model.lower()) and not (
            self.model.endswith("-free") or "free" in self.model.lower()
        ):
            payload["thinking"] = {"type": "enabled"}
            # 10/10: effort dial — the Config tool's `effort` setting now
            # reaches the payload (was hardcoded "high"; default unchanged).
            payload["reasoning_effort"] = get_effort()
        return payload

    @staticmethod
    def _log_payload_size(payload: dict):
        import os

        if not os.environ.get("CODING_AGENT_DEBUG"):
            return
        msg_bytes = sum(len(json.dumps(m, ensure_ascii=False)) for m in payload.get("messages", []))
        tools_bytes = sum(len(json.dumps(t, ensure_ascii=False)) for t in payload.get("tools", []))
        total_bytes = sum(
            len(json.dumps(v, ensure_ascii=False)) for v in payload.values() if v is not None
        )
        print(
            f"\n  [DBG] payload: msgs={msg_bytes:,}B  tools={tools_bytes:,}B  total={total_bytes:,}B"
        )

    async def _try_stream(
        self, payload, url, headers, attempt, stream_callback, think_callback, started_at=None
    ) -> dict | None:
        """Execute one streaming attempt."""
        timeout = httpx.Timeout(connect=30.0, read=self.timeout_sec, write=30.0, pool=30.0)
        async with (
            httpx.AsyncClient(timeout=timeout) as client,
            client.stream("POST", url, headers=headers, json=payload) as resp,
        ):
            if resp.status_code in self.retryable_codes and self._retry_allowed(
                attempt, started_at
            ):
                delay = self._retry_delay(resp, attempt)
                print(
                    f"\n  [RETRY] HTTP {resp.status_code} in {delay:.1f}s ({attempt + 2}/{self.max_retries + 1})"
                )
                await asyncio.sleep(delay)
                raise httpx.HTTPStatusError(
                    f"Retryable {resp.status_code}", request=resp.request, response=resp
                )
            if resp.status_code >= 400:
                await resp.aread()
            resp.raise_for_status()
            msg = await self._read_stream(resp, stream_callback, think_callback)
            if not str((msg or {}).get("content", "")).startswith("[API Error:"):
                self._note_success()
            return msg

    async def _read_stream(self, resp, stream_callback, think_callback) -> dict | None:
        """Read and parse a streaming response, capturing usage."""
        content_chunks: list[str] = []
        reasoning_chunks: list[str] = []
        tool_calls_map: dict[int, dict] = {}
        usage: dict = {}
        finish_reason: str = ""
        stream_error = None
        async for line in resp.aiter_lines():
            if not line or not line.startswith("data: "):
                continue
            data_str = line[6:]
            if data_str == "[DONE]":
                break
            try:
                chunk = json.loads(data_str)
            except json.JSONDecodeError:
                continue
            # Capture usage from any chunk (final chunk with include_usage)
            if chunk.get("usage"):
                usage = chunk["usage"]
            choices = chunk.get("choices", [])
            if not choices:
                # A gateway error event (HTTP 200, no choices) — remember
                # it; if nothing usable arrives, it becomes the result
                # instead of an empty "successful" message (10.8.2).
                if isinstance(chunk, dict) and chunk.get("error"):
                    stream_error = chunk["error"]
                continue
            choice0 = choices[0]
            # Capture finish_reason when present (e.g. "stop", "length", "tool_calls")
            fr = choice0.get("finish_reason")
            if fr:
                finish_reason = fr
            delta = choice0.get("delta", {})
            think_token = delta.get("reasoning_content", "")
            if think_token:
                reasoning_chunks.append(think_token)
                if think_callback:
                    think_callback(think_token)
            token = delta.get("content", "")
            if token:
                content_chunks.append(token)
                if stream_callback:
                    stream_callback(token)
            for tc in delta.get("tool_calls") or []:
                idx = tc.get("index", 0)
                if idx not in tool_calls_map:
                    tool_calls_map[idx] = {"id": "", "name": "", "arguments": ""}
                if tc.get("id"):
                    tool_calls_map[idx]["id"] = tc["id"]
                func = tc.get("function", {})
                if "name" in func:
                    tool_calls_map[idx]["name"] += func["name"]
                if "arguments" in func:
                    tool_calls_map[idx]["arguments"] += func["arguments"]
        if (
            stream_error is not None
            and not content_chunks
            and not reasoning_chunks
            and not tool_calls_map
        ):
            # The gateway failed the request inside an HTTP-200 stream
            # (e.g. api.cline.bot's stream_initialization_failed when the
            # upstream model id is dead). Returning an empty "successful"
            # message here made the agent loop finish with an "empty
            # reply" report instead of rotating models — surface the real
            # error in the [API Error] contract it already handles.
            return {"role": "assistant", "content": _gateway_error_text(stream_error)}
        msg = self._assemble_message(content_chunks, reasoning_chunks, tool_calls_map)
        if usage:
            msg["_usage"] = usage
        if finish_reason:
            msg["_finish_reason"] = finish_reason
        self._record_success()
        return msg

    @staticmethod
    def _assemble_message(content_chunks, reasoning_chunks, tool_calls_map) -> dict:
        content = "".join(content_chunks)
        reasoning = "".join(reasoning_chunks)
        message: dict = {"role": "assistant", "content": content}
        if reasoning:
            message["reasoning_content"] = reasoning
        if tool_calls_map:
            message["tool_calls"] = []
            for idx in sorted(tool_calls_map.keys()):
                tc = tool_calls_map[idx]
                message["tool_calls"].append(
                    {
                        "id": tc["id"] or f"call_{idx}",
                        "type": "function",
                        "function": {"name": tc["name"], "arguments": tc["arguments"]},
                    }
                )
        return message

    @staticmethod
    def _extract_error_detail(resp) -> str:
        """Best-effort human-readable message from a provider error response.

        Providers disagree on shape: OpenAI uses {"error":{"message","code"}},
        others {"message"}/{"detail"}/{"error":"..."}. Returns "" when nothing
        useful is found so callers can fall back to the raw status code.
        """
        try:
            data = resp.json()
        except Exception:
            try:
                return (resp.text or "").strip()[:300]
            except Exception:
                return ""
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                msg = str(err.get("message") or "").strip()
                ecode = str(err.get("code") or "").strip()
                if msg and ecode:
                    return f"{ecode}: {msg}"[:300]
                if msg or ecode:
                    return (msg or ecode)[:300]
            if isinstance(err, str) and err.strip():
                return err.strip()[:300]
            for k in ("message", "detail", "error_description"):
                v = data.get(k)
                if v and str(v).strip():
                    return str(v).strip()[:300]
        try:
            return (resp.text or "").strip()[:300]
        except Exception:
            return ""

    def _handle_http_error(
        self, e: httpx.HTTPStatusError, attempt: int, started_at: float | None = None
    ) -> dict | None:
        if e.response.status_code in self.retryable_codes and self._retry_allowed(
            attempt, started_at
        ):
            delay = self._retry_delay(e.response, attempt)
            print(
                f"\n  [RETRY] HTTP {e.response.status_code} in {delay:.1f}s ({attempt + 2}/{self.max_retries + 1})"
            )
            return None
        code = e.response.status_code
        detail = self._extract_error_detail(e.response)
        try:
            err_text = e.response.text[:500]
        except Exception:
            err_text = "(unknown - response not read)"
        print(f"\n  [ERR] API Error ({code}): {detail or err_text}")
        if code in (401, 403):
            if "cline.bot" in (self.base_url or "") and not detail:
                # Bare 401 from api.cline.bot almost always means the Cline
                # session token was rejected/expired (often because
                # fresh_token() failed silently upstream in providers.py).
                why = "The Cline session token was rejected or has expired."
                hint = (
                    "Run `cline` (or `cline auth`) to re-login, or set CLINEPASS_API_KEY in .env."
                )
            elif self._is_opencode_go():
                why = detail or "OpenCode Go rejected this key or has no Go plan."
                hint = (
                    "OpenCode Go needs an active Go / Go Plus / Go Teams "
                    "subscription on the account that owns OPENCODE_API_KEY. "
                    "Subscribe at https://opencode.ai/console/go, or switch "
                    "back with /model opencode <model>."
                )
            else:
                why = detail or "The API key was rejected by the provider."
                if "cline.bot" in (self.base_url or ""):
                    # Already on the Cline gateway — "switch to ClinePass"
                    # would be a no-op. An ENTITLEMENT 403 means no active
                    # plan; anything else means the session/key is bad.
                    hint = (
                        "Check your Cline plan/subscription, or switch to a free path: "
                        "/model cline-usage minimax/minimax-m2.5, or "
                        "/model ollama luckyd:8b."
                    )
                else:
                    hint = (
                        "Check the key in your repo .env, or switch to ClinePass "
                        "(CODING_AGENT_PROVIDER=clinepass) to use your logged-in Cline account."
                    )
            return {
                "role": "assistant",
                "content": f"[API Error: {code} — authentication failed] {why} {hint}",
            }
        if code == 402:
            why = f"{detail} " if detail else ""
            if "cline.bot" in (self.base_url or ""):
                # 10.4: an exhausted Cline Credits balance 402s every
                # usage-billed call — record the signal so auto-selection
                # steers away from Cline for 24 hours. (No balance API
                # exists; the 402 is the only trigger.)
                record_cline_credit_exhausted(
                    f"HTTP 402 from {self.base_url} ({self.model}): {detail or 'payment required'}"
                )
            return {
                "role": "assistant",
                "content": (
                    f"[API Error: 402 — payment required] {why}"
                    "Balance exhausted. Top up credits, switch to a free-tier model "
                    "(/model cline-usage minimax/minimax-m2.5), or use local Ollama "
                    "(/model ollama luckyd:8b)."
                ),
            }
        if code == 429:
            why = f"{detail} " if detail else ""
            if self._is_opencode_go():
                return {
                    "role": "assistant",
                    "content": (
                        f"[API Error: 429 — rate limited] {why}"
                        "Your OpenCode Go 5-hour/weekly/monthly allowance may be "
                        "used up. Check https://opencode.ai/console/go, wait for "
                        "the window to reset, or /model to a free provider."
                    ),
                }
            return {
                "role": "assistant",
                "content": (
                    f"[API Error: 429 — rate limited] {why}"
                    "Wait and retry, or use /model to switch to a different model."
                ),
            }
        why = f" {detail}" if detail else ""
        return {"role": "assistant", "content": f"[API Error: {code}]{why}"}

    async def chat_nonstreaming(
        self, messages, tools=None, stream_callback=None, think_callback=None
    ) -> dict | None:
        """Non-streaming fallback"""
        if self._is_google():
            return await self._google_chat(
                messages, tools, stream_callback, think_callback, stream=False
            )
        url = f"{self.base_url}/chat/completions"
        headers = self._request_headers()
        messages = await self.context_manager.compact(messages)
        payload = self._build_payload(messages, tools, stream=False)
        try:
            resp = await self._http_post(url, headers, payload)
            data = resp.json()
            # Some gateways (e.g. ClinePass) wrap the completion in {"data": {...}}.
            if "choices" not in data and isinstance(data.get("data"), dict):
                data = data["data"]
            if "choices" not in data and data.get("error"):
                # Gateway error body on HTTP 200 (e.g. Cline's
                # {"error": "… status 404 …", "success": false}) — surface
                # it like an HTTP error instead of an empty message.
                return {"role": "assistant", "content": _gateway_error_text(data["error"])}
            choice = data.get("choices", [{}])[0]
            msg = choice.get("message", {})
            reasoning = msg.get("reasoning_content", "")
            if reasoning and think_callback:
                think_callback(reasoning)
            content = msg.get("content", "")
            if content and stream_callback:
                stream_callback(content)
            # Attach usage for cost tracking
            usage = data.get("usage", {})
            if usage:
                msg["_usage"] = usage
            fr = choice.get("finish_reason")
            if fr:
                msg["_finish_reason"] = fr
            self._record_success()
            return msg
        except Exception as e:
            print(f"\n  [ERR] Non-streaming fallback also failed: {e}")
            return None

    async def _http_post(self, url: str, headers: dict, payload: dict) -> httpx.Response:
        """HTTP POST with retry for non-streaming calls."""
        last_exc = None
        started_at = time.monotonic()
        for attempt in range(self.max_retries + 1):
            try:
                timeout = httpx.Timeout(connect=30.0, read=self.timeout_sec, write=30.0, pool=30.0)
                async with httpx.AsyncClient(timeout=timeout) as client:
                    resp = await client.post(url, headers=headers, json=payload)
                    if resp.status_code in self.retryable_codes and self._retry_allowed(
                        attempt, started_at
                    ):
                        delay = self._retry_delay(resp, attempt)
                        print(
                            f"\n  [RETRY] HTTP {resp.status_code} in {delay:.1f}s ({attempt + 2}/{self.max_retries + 1})"
                        )
                        await asyncio.sleep(delay)
                        continue
                    resp.raise_for_status()
                    return resp
            except (
                httpx.TimeoutException,  # Read/Connect/Write/PoolTimeout
                httpx.ConnectError,
                httpx.RemoteProtocolError,
            ) as e:
                last_exc = e
                if self._retry_allowed(attempt, started_at):
                    delay = self._retry_delay(None, attempt)
                    print(
                        f"\n  [RETRY] Connection: {e} in {delay:.1f}s ({attempt + 2}/{self.max_retries + 1})"
                    )
                    await asyncio.sleep(delay)
                else:
                    raise
            except httpx.HTTPStatusError as e:
                # We only land here when the inline branch above decided NOT
                # to retry (non-retryable code, attempts exhausted, or the
                # retry time budget is blown). The old conditional could fall
                # through silently when the budget was exceeded on a
                # retryable code — burning another request per remaining
                # attempt and finally returning None, which crashed callers
                # with a confusing AttributeError instead of the real HTTP
                # error. Always surface the real error.
                print(f"\n  [ERR] API Error ({e.response.status_code}): {e.response.text[:500]}")
                raise
        if last_exc:
            raise last_exc
        # Unreachable: every path above returns, continues, or raises — but
        # never resolve to an implicit None (callers do resp.json()).
        raise RuntimeError("_http_post exited without a response or an error")
