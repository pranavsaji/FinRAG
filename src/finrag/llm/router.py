"""
LLM routing utilities that abstract over OpenAI-compatible clients.

Features:
- Model inventory & existence checks
- Endpoint selection ("Responses" vs "Chat") with GPT-5 special-casing
- Robust text extraction from both APIs
- Safe, multi-encoding retry logic for Responses API
"""

from __future__ import annotations

from typing import List, Tuple, Optional
from openai import OpenAI


# ----------------- Model inventory / existence ------------------------------------


def list_models_safe(client: OpenAI) -> List[str]:
    """
    Best-effort enumeration of accessible model IDs; returns [] if call fails.
    """
    try:
        models = client.models.list()
        return sorted([m.id for m in getattr(models, "data", []) if getattr(m, "id", None)])
    except Exception:
        return []


def model_exists(client: OpenAI, model_id: str) -> Tuple[bool, str]:
    """
    Attempt to retrieve a model. If that fails, fall back to list_models_safe.
    Returns (exists, error_text_if_any).
    """
    try:
        client.models.retrieve(model_id)
        return True, ""
    except Exception as e:
        try:
            ids = list_models_safe(client)
            if ids and model_id in ids:
                return True, ""
        except Exception:
            pass
        return False, str(e)


# ----------------- Endpoint selection ---------------------------------------------


def choose_endpoint(model_id: str, forced: str = "Auto") -> str:
    """
    Returns one of: 'Responses', 'Chat'
    Auto policy:
      - Models starting with 'gpt-5' or containing '.search' -> Responses
      - Otherwise -> Chat
    """
    if forced in ("Responses", "Chat"):
        return forced
    mid = (model_id or "").lower()
    if mid.startswith("gpt-5") or ".search" in mid:
        return "Responses"
    return "Chat"


# ----------------- Response text extractors ---------------------------------------


def _extract_chat_text(resp) -> str:
    try:
        msg = resp.choices[0].message
        content = getattr(msg, "content", None)
        if isinstance(content, str) and content.strip():
            return content
        if isinstance(content, list):
            parts = []
            for p in content:
                if isinstance(p, dict):
                    t = p.get("text") or p.get("content") or ""
                else:
                    t = getattr(p, "text", "") or getattr(p, "content", "") or ""
                if t:
                    parts.append(t)
            if parts:
                return "\n".join(parts)
        refusal = getattr(msg, "refusal", None)
        if isinstance(refusal, str) and refusal.strip():
            return refusal
    except Exception:
        pass
    return ""


def _extract_responses_text(resp) -> str:
    text = getattr(resp, "output_text", "") or ""
    if text:
        return text
    try:
        out = getattr(resp, "output", []) or []
        chunks = []
        for item in out:
            content = getattr(item, "content", []) or []
            for part in content:
                if isinstance(part, dict):
                    t = part.get("text") or part.get("content") or ""
                else:
                    t = getattr(part, "text", "") or getattr(part, "content", "") or ""
                if t:
                    chunks.append(t)
        if chunks:
            return "\n".join(chunks)
    except Exception:
        pass
    return ""


def _flatten_messages_for_input(messages: List[dict]) -> str:
    buf = []
    for m in messages:
        role = m.get("role", "user")
        content = (m.get("content") or "").strip()
        if content:
            buf.append(f"[{role}]\n{content}")
    return "\n\n".join(buf)


def convo_to_responses_input(messages: List[dict]) -> list:
    return [{"role": m.get("role", "user"), "content": m.get("content", "")} for m in messages if m.get("content")]


# ----------------- Unified safe caller --------------------------------------------


def call_llm_safely(
    client: OpenAI,
    model_id: str,
    messages: List[dict],
    endpoint_pref: str = "Auto",
    max_tokens: int = 2500,
    temperature: Optional[float] = None,
) -> Tuple[str, str]:
    """
    Tries the preferred/auto route, with smart fallback and multiple encodings.
    Always returns (text, route) or raises RuntimeError with detailed reasons.

    - For GPT-5 family:
        * Responses API uses `max_output_tokens`; Chat uses `max_completion_tokens`
        * Temperature must be 1.0 (API limitation), we only pass it when exactly 1.0
    - For non-GPT-5:
        * Chat uses `max_tokens`; Responses uses `max_output_tokens`
        * Temperature forwarded if provided
    """
    mid_lower = (model_id or "").lower()
    is_gpt5 = mid_lower.startswith("gpt-5")
    first_route = choose_endpoint(model_id, endpoint_pref)

    # Route order (prefer Responses for GPT-5/.search; otherwise Chat first)
    if first_route == "Responses":
        routes = ["Responses", "Chat"]
    elif first_route == "Chat":
        routes = ["Chat", "Responses"] if is_gpt5 else ["Chat"]
    else:
        routes = ["Responses", "Chat"] if (is_gpt5 or ".search" in mid_lower) else ["Chat", "Responses"]

    errors: List[str] = []

    def try_responses(msgs) -> Tuple[bool, str]:
        errs = []
        encodings = [
            ("input_list", dict(input=convo_to_responses_input(msgs))),
            ("messages_list", dict(messages=convo_to_responses_input(msgs))),  # some SDKs accept this
            ("input_flat", dict(input=_flatten_messages_for_input(msgs))),
        ]
        for tag, extra in encodings:
            kwargs = dict(model=model_id, max_output_tokens=max_tokens, **extra)
            # GPT-5: only allow temperature=1.0
            if is_gpt5 and temperature == 1.0:
                kwargs["temperature"] = 1.0
            elif (not is_gpt5) and (temperature is not None):
                kwargs["temperature"] = temperature
            try:
                r = client.responses.create(**kwargs)
                text = _extract_responses_text(r)
                if text:
                    return True, text
                errs.append(f"({tag}) returned no text")
            except Exception as e:
                errs.append(f"({tag}) {e}")
                continue
        return False, "Responses failed: " + " | ".join(errs) if errs else "Responses call returned no text."

    def try_chat(msgs) -> Tuple[bool, str]:
        if is_gpt5:
            kwargs = dict(model=model_id, messages=msgs, max_completion_tokens=max_tokens)
            if temperature == 1.0:
                kwargs["temperature"] = 1.0
        else:
            kwargs = dict(model=model_id, messages=msgs, max_tokens=max_tokens)
            if temperature is not None:
                kwargs["temperature"] = temperature
        try:
            r = client.chat.completions.create(**kwargs)
            text = _extract_chat_text(r)
            if text:
                return True, text
            return False, "Chat call returned no text."
        except Exception as e:
            return False, f"Chat error: {e}"

    for route in routes:
        ok, out = (try_responses(messages) if route == "Responses" else try_chat(messages))
        if ok:
            return out, route
        errors.append(out)

    raise RuntimeError(f"All endpoints failed for model '{model_id}'. " + " | ".join(errors))
