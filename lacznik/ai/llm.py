"""One OpenAI-compatible client for every model provider.

Cloud (Z.ai GLM, OpenRouter) and local servers (Ollama, LM Studio, llama.cpp, vLLM) all
speak POST {base_url}/chat/completions with the same `tools` format, so switching from
cloud to local is a change in .env, not in code.

Each role has a failover chain, e.g.
    LLM_PLANNER=openrouter:z-ai/glm-5.2,zai:glm-5.2,ollama:qwen3.5:9b
A model that fails (network down, 5xx, 429) is skipped for a while and the next one is
tried. If every model in the chain is down, callers fall back to deterministic rules.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from .. import config

PROVIDERS: dict[str, dict[str, Any]] = {
    "openrouter": {"base_url": "https://openrouter.ai/api/v1", "key_env": "OPENROUTER_API_KEY",
                   "headers": {"HTTP-Referer": "https://github.com/joleksia/best-hacking-league-2026",
                               "X-Title": "Lacznik crisis coordination"}},
    "zai": {"base_url": "https://api.z.ai/api/paas/v4", "base_env": "ZAI_BASE_URL", "key_env": "ZAI_API_KEY"},
    "ollama": {"base_url": "http://localhost:11434/v1", "base_env": "OLLAMA_BASE_URL", "key": "ollama", "local": True},
    "lmstudio": {"base_url": "http://localhost:1234/v1", "base_env": "LMSTUDIO_BASE_URL", "key": "lm-studio",
                 "local": True},
    "llamacpp": {"base_url": "http://localhost:8080/v1", "base_env": "LLAMACPP_BASE_URL", "key": "none",
                 "local": True},
    "custom": {"base_url": "", "base_env": "CUSTOM_BASE_URL", "key_env": "CUSTOM_API_KEY"},
}

DEFAULT_CHAINS = {
    "planner": "openrouter:z-ai/glm-5.2,zai:glm-5.2",
    "verifier_1": "openrouter:qwen/qwen3.8-27b",
    "verifier_2": "openrouter:deepseek/deepseek-v4.1-flash",
}
ROLE_ENV = {"planner": "LLM_PLANNER", "verifier_1": "LLM_VERIFIER_1", "verifier_2": "LLM_VERIFIER_2",
            "reporter": "LLM_REPORTER"}


class LLMError(Exception):
    pass


class AllModelsDown(LLMError):
    """No model in the role's chain answered; switch to rule mode."""


@dataclass
class ModelSpec:
    provider: str
    model: str
    base_url: str
    api_key: str
    headers: dict[str, str] = field(default_factory=dict)
    local: bool = False

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}"

    @property
    def configured(self) -> bool:
        return bool(self.base_url) and bool(self.api_key)


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict
    raw: str
    error: str | None = None


@dataclass
class Completion:
    content: str
    tool_calls: list[ToolCall]
    model: str
    latency_ms: int
    usage: dict | None = None
    raw_message: dict | None = None


def parse_spec(text: str) -> ModelSpec | None:
    """'provider:model' -> ModelSpec. The model part may itself contain ':' (e.g. qwen3.5:9b)."""
    text = text.strip()
    if not text or ":" not in text:
        return None
    provider, model = text.split(":", 1)
    provider = provider.strip().lower()
    p = PROVIDERS.get(provider)
    if not p:
        return None
    base = os.environ.get(p.get("base_env", ""), "") or p["base_url"]
    key = p.get("key") or os.environ.get(p.get("key_env", ""), "")
    return ModelSpec(provider, model.strip(), base.rstrip("/"), key, dict(p.get("headers", {})), bool(p.get("local")))


def chain(role: str) -> list[ModelSpec]:
    env_name = ROLE_ENV.get(role, "")
    raw = os.environ.get(env_name, "")
    if not raw and role == "reporter":
        raw = os.environ.get("LLM_PLANNER", "") or DEFAULT_CHAINS["planner"]
    raw = raw or DEFAULT_CHAINS.get(role, "")
    specs = [parse_spec(part) for part in raw.split(",")]
    return [s for s in specs if s is not None]


# ---------------------------------------------------------------- health tracking
_lock = threading.Lock()
_down_until: dict[str, float] = {}
_last: dict[str, dict] = {}
_force_offline = False


def set_force_offline(value: bool) -> None:
    """Simulate a cloud outage (demo switch): cloud providers are treated as unreachable."""
    global _force_offline
    _force_offline = value


def force_offline() -> bool:
    return _force_offline


def _mark(spec: ModelSpec, ok: bool, *, error: str = "", latency_ms: int = 0, cooldown: float = 0) -> None:
    with _lock:
        _last[spec.label] = {"ok": ok, "error": error[:300], "latency_ms": latency_ms, "at": time.time()}
        if ok:
            _down_until.pop(spec.label, None)
        elif cooldown:
            _down_until[spec.label] = time.time() + cooldown


def _usable(spec: ModelSpec) -> bool:
    if not spec.configured:
        return False
    if _force_offline and not spec.local:
        return False
    return _down_until.get(spec.label, 0) <= time.time()


def available(role: str) -> bool:
    return any(_usable(s) for s in chain(role))


def status() -> dict:
    out = {}
    for role in ("planner", "verifier_1", "verifier_2", "reporter"):
        out[role] = [{"model": s.label, "configured": s.configured, "local": s.local,
                      "usable": _usable(s), "last": _last.get(s.label)} for s in chain(role)]
    out["force_offline"] = _force_offline
    return out


# ---------------------------------------------------------------- calling
_THINK = re.compile(r"<think>.*?</think>", re.S)
_TOOL_TAG = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)


def _parse_args(raw: Any) -> tuple[dict, str | None]:
    if isinstance(raw, dict):
        return raw, None
    if raw is None or raw == "":
        return {}, None
    try:
        val = json.loads(raw)
        return (val, None) if isinstance(val, dict) else ({}, "arguments are not a JSON object")
    except json.JSONDecodeError as e:
        return {}, f"invalid JSON arguments: {e}"


def _parse_message(msg: dict) -> tuple[str, list[ToolCall]]:
    content = _THINK.sub("", msg.get("content") or "").strip()
    calls: list[ToolCall] = []
    for i, tc in enumerate(msg.get("tool_calls") or []):
        fn = tc.get("function") or {}
        args, err = _parse_args(fn.get("arguments"))
        calls.append(ToolCall(tc.get("id") or f"call_{i}", fn.get("name") or "", args,
                              fn.get("arguments") if isinstance(fn.get("arguments"), str) else json.dumps(args), err))
    if not calls and content:
        # some local models print tool calls as text: <tool_call>{"name":..,"arguments":{..}}</tool_call>
        for i, m in enumerate(_TOOL_TAG.finditer(content)):
            try:
                obj = json.loads(m.group(1))
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and obj.get("name"):
                args, err = _parse_args(obj.get("arguments", {}))
                calls.append(ToolCall(f"text_call_{i}", obj["name"], args, json.dumps(args), err))
        if calls:
            content = _TOOL_TAG.sub("", content).strip()
    return content, calls


def _post(spec: ModelSpec, body: dict, timeout: float) -> dict:
    headers = {"Authorization": f"Bearer {spec.api_key}", "Content-Type": "application/json", **spec.headers}
    with httpx.Client(timeout=timeout) as client:
        resp = client.post(f"{spec.base_url}/chat/completions", headers=headers, json=body)
    if resp.status_code >= 400:
        raise LLMError(f"HTTP {resp.status_code}: {resp.text[:300]}")
    try:
        return resp.json()
    except ValueError as e:
        raise LLMError(f"non-JSON response: {resp.text[:200]}") from e


def call(spec: ModelSpec, messages: list[dict], tools: list[dict] | None = None, json_mode: bool = False,
         temperature: float = 0.2, max_tokens: int = 1500, timeout: float | None = None) -> Completion:
    body: dict[str, Any] = {"model": spec.model, "messages": messages, "temperature": temperature,
                            "max_tokens": max_tokens}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    t0 = time.time()
    try:
        data = _post(spec, body, timeout or config.LLM_TIMEOUT_S)
    except LLMError as e:
        if json_mode and "HTTP 400" in str(e):  # provider without response_format support
            body.pop("response_format", None)
            data = _post(spec, body, timeout or config.LLM_TIMEOUT_S)
        else:
            raise
    choices = data.get("choices") or []
    if not choices:
        raise LLMError(f"no choices in response: {str(data)[:200]}")
    msg = choices[0].get("message") or {}
    content, calls = _parse_message(msg)
    return Completion(content, calls, spec.label, int((time.time() - t0) * 1000), data.get("usage"), msg)


def chat(role: str, messages: list[dict], tools: list[dict] | None = None, json_mode: bool = False,
         temperature: float = 0.2, max_tokens: int = 1500) -> Completion:
    """Call the first usable model in the role's chain, failing over on errors."""
    errors = []
    for spec in chain(role):
        if not _usable(spec):
            continue
        try:
            c = call(spec, messages, tools, json_mode, temperature, max_tokens)
        except httpx.TimeoutException as e:
            _mark(spec, False, error=f"timeout: {e}", cooldown=60)
            errors.append(f"{spec.label}: timeout")
        except httpx.TransportError as e:  # DNS, refused, no network
            _mark(spec, False, error=f"network: {e}", cooldown=60)
            errors.append(f"{spec.label}: network")
        except LLMError as e:
            msg = str(e)
            cooldown = 300 if any(f"HTTP {c}" in msg for c in (401, 403, 404)) else 30
            _mark(spec, False, error=msg, cooldown=cooldown)
            errors.append(f"{spec.label}: {msg[:120]}")
        else:
            _mark(spec, True, latency_ms=c.latency_ms)
            return c
    raise AllModelsDown("; ".join(errors) or f"no configured model for role {role}")


def extract_json(text: str) -> dict | None:
    """Parse a JSON object from model output (tolerates ```json fences and surrounding text)."""
    text = _THINK.sub("", text or "").strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        val = json.loads(text[start:end + 1])
        return val if isinstance(val, dict) else None
    except json.JSONDecodeError:
        return None


def doctor() -> dict:
    """One tiny tool-calling request per configured model; reports what works."""
    tool = [{"type": "function", "function": {"name": "ping", "description": "Echo a number.",
                                              "parameters": {"type": "object", "properties": {"value": {"type": "integer"}},
                                                             "required": ["value"]}}}]
    msgs = [{"role": "user", "content": "Call the ping tool with value 42. Do not answer in text."}]
    report: dict[str, Any] = {}
    seen = set()
    for role in ("planner", "verifier_1", "verifier_2", "reporter"):
        report[role] = []
        for spec in chain(role):
            entry: dict[str, Any] = {"model": spec.label, "configured": spec.configured}
            if not spec.configured:
                entry["result"] = "missing API key or base URL"
            elif spec.label in seen:
                entry["result"] = "checked above"
            else:
                seen.add(spec.label)
                try:
                    c = call(spec, msgs, tool, timeout=45)
                    ok = any(tc.name == "ping" and tc.arguments.get("value") == 42 for tc in c.tool_calls)
                    entry.update({"result": "ok" if ok else "answered, but no correct tool call",
                                  "tool_calling": ok, "latency_ms": c.latency_ms})
                    _mark(spec, True, latency_ms=c.latency_ms)
                except Exception as e:  # report every failure kind
                    entry["result"] = f"error: {e}"[:300]
            report[role].append(entry)
    return report
