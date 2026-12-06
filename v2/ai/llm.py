"""One OpenAI-compatible client for every model provider (kept from v1, Q19: same providers, keys and fallbacks).

v2 has two roles: "main" (translate, pick the goal, phrase answers) and "verifier" (checks a big plan, TREE 9).
The .env names are v1's, so an existing .env works unchanged: LLM_PLANNER is the main chain, LLM_VERIFIER_1 the
verifier chain, LLM_OFFLINE_MODEL / LLM_OFFLINE_VERIFIER the local model tried last.

Cloud (Z.ai GLM, OpenRouter) and local servers (Ollama, LM Studio, llama.cpp, vLLM) all
speak POST {base_url}/chat/completions with the same `tools` format, so switching from
cloud to local is a change in .env, not in code.

Each role has a failover chain, e.g.
    LLM_PLANNER=zai:glm-5.2,ollama:qwen3:8b
A model that fails (network down, 5xx, 429) is skipped for a while and the next one is
tried. If every model in the chain is down, callers fall back to deterministic rules.
"""
from __future__ import annotations

import json
import os
import re
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import httpx


PROVIDERS: dict[str, dict[str, Any]] = {
    "openrouter": {"base_url": "https://openrouter.ai/api/v1", "base_env": "OPENROUTER_BASE_URL",
                   "key_env": "OPENROUTER_API_KEY",
                   "headers": {"HTTP-Referer": "https://github.com/joleksia/best-hacking-league-2026",
                               "X-Title": "Lacznik crisis coordination"}},
    "zai": {"base_url": "https://api.z.ai/api/paas/v4", "base_env": "ZAI_BASE_URL", "key_env": "ZAI_API_KEY"},
    # local Ollama ignores the key; set OLLAMA_API_KEY for an Ollama server behind a proxy or other auth
    "ollama": {"base_url": "http://localhost:11434/v1", "base_env": "OLLAMA_BASE_URL", "key_env": "OLLAMA_API_KEY",
               "key": "ollama", "local": True},
    "lmstudio": {"base_url": "http://localhost:1234/v1", "base_env": "LMSTUDIO_BASE_URL", "key": "lm-studio",
                 "local": True},
    "llamacpp": {"base_url": "http://localhost:8080/v1", "base_env": "LLAMACPP_BASE_URL", "key": "none",
                 "local": True},
    "custom": {"base_url": "", "base_env": "CUSTOM_BASE_URL", "key_env": "CUSTOM_API_KEY"},
}

# GLM comes straight from Z.ai (ZAI_API_KEY); OpenRouter is used only for the Qwen verifier, so the
# verifier is a different model family from the planner (no self-preference).
DEFAULT_CHAINS = {
    "main": "zai:glm-5.2",
    "verifier": "openrouter:qwen/qwen3.8-27b",
}
ROLE_ENV = {"main": "LLM_PLANNER", "verifier": "LLM_VERIFIER_1"}
ROLES = ("main", "verifier")
LLM_TIMEOUT_S = float(os.environ.get("LACZNIK_LLM_TIMEOUT", "60"))
LOCAL_LLM_TIMEOUT_S = float(os.environ.get("LACZNIK_LOCAL_LLM_TIMEOUT", "180"))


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
    fallback: str = ""            # "" | "default" | "planner": added because nothing configured was usable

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
    key = os.environ.get(p.get("key_env", ""), "") or p.get("key") or ""
    return ModelSpec(provider, model.strip(), base.rstrip("/"), key, dict(p.get("headers", {})), bool(p.get("local")))


def _parse_chain(raw: str) -> list[ModelSpec]:
    return [s for s in (parse_spec(part) for part in raw.split(",")) if s is not None]


OFFLINE_ENV = {"main": ("LLM_OFFLINE_MODEL", "ollama:qwen3:8b"),
               "verifier": ("LLM_OFFLINE_VERIFIER", "ollama:qwen3:8b")}   # Q17: the same local model may verify   # one local model for both roles


def offline_spec(role: str) -> ModelSpec | None:
    """The local model tried after every cloud model of the role and before rule mode.
    LLM_OFFLINE_MODEL / LLM_OFFLINE_VERIFIER = provider:model, or 'off' to disable."""
    env_name, default = OFFLINE_ENV.get(role, ("", ""))
    raw = os.environ.get(env_name, default).strip() if env_name else ""
    if not raw or raw.lower() in ("off", "none", "0"):
        return None
    return parse_spec(raw)


def chain(role: str) -> list[ModelSpec]:
    """Failover chain of a role: the models named in .env (or the defaults), then - for the verifier,
    if none of those has a key - the default chain's configured models, then the local offline model
    (LLM_OFFLINE_MODEL / LLM_OFFLINE_VERIFIER, default Ollama). After the last one: rule mode."""
    env_name = ROLE_ENV.get(role, "")
    raw = os.environ.get(env_name, "")
    specs = _parse_chain(raw or DEFAULT_CHAINS.get(role, ""))
    if role == "verifier" and not any(s.configured for s in specs):
        # e.g. only a Z.ai key while .env names OpenRouter verifiers: borrow the default chain's
        # configured models, then (last resort) the planner's models, instead of verifying nothing
        seen = {s.label for s in specs}
        extra = [s for s in _parse_chain(DEFAULT_CHAINS[role]) if s.configured and s.label not in seen]
        for s in extra:
            s.fallback = "default"
        if not extra:
            planner = _parse_chain(os.environ.get("LLM_PLANNER", "") or DEFAULT_CHAINS["main"])
            extra = [s for s in planner if s.configured and s.label not in seen]
            for s in extra:
                s.fallback = "planner"
        specs += extra
    off = offline_spec(role)
    if off and not any(s.local for s in specs):
        off.fallback = off.fallback or "offline"
        specs.append(off)          # cloud → local (offline mode) → rule mode
    return specs


# ---------------------------------------------------------------- health tracking
_lock = threading.Lock()
_down_until: dict[str, float] = {}
_last: dict[str, dict] = {}
_force_offline = False


def set_force_offline(value: bool) -> None:
    """Treat every cloud provider as unreachable (used by tests; the demo pulls the real network cable)."""
    global _force_offline
    _force_offline = value


def force_offline() -> bool:
    return _force_offline


# ---------------------------------------------------------------- is the Internet there?
NET_EVERY_S = 10.0
_net: dict[str, Any] = {"ok": True, "at": 0.0, "thread": None}


def _cloud_hosts() -> list[tuple[str, int]]:
    hosts = set()
    for role in ROLES:
        for s in chain(role):
            u = urlparse(s.base_url or "")
            if not s.local and u.hostname:
                hosts.add((u.hostname, u.port or (443 if u.scheme == "https" else 80)))
    return sorted(hosts)


def _probe_net() -> bool:
    """One TCP connect (1.5 s at most) to a cloud provider: works also when the OS still has the name cached."""
    hosts = _cloud_hosts()
    if not hosts:
        return True
    for host, port in hosts:
        try:
            with socket.create_connection((host, port), timeout=1.5):
                return True
        except OSError:
            continue
    return False


def _net_loop() -> None:
    while True:
        time.sleep(NET_EVERY_S)
        _net.update(ok=_probe_net(), at=time.time())


def online() -> bool:
    """Is the Internet reachable? Checked in the background every 10 s, so a request never waits for it. Unplug the
    network and within ~10 s every cloud model shows as offline, the badge says local, and requests go straight to
    the local model without a failed cloud call first. LACZNIK_NET_CHECK=0 turns the check off (tests)."""
    if os.environ.get("LACZNIK_NET_CHECK", "1") == "0":
        return True
    if _net["thread"] is None:
        _net.update(ok=_probe_net(), at=time.time())
        _net["thread"] = threading.Thread(target=_net_loop, daemon=True, name="net-check")
        _net["thread"].start()
    return bool(_net["ok"])


def describe_error(e: BaseException) -> str:
    """A short, human reason for a failed call (no stack-trace wording in the UI)."""
    if isinstance(e, httpx.ConnectError) or "nodename nor servname" in str(e) or "Name or service not known" in str(e) \
            or "Temporary failure in name resolution" in str(e):
        return "offline: cannot reach the server (no internet?)"
    if isinstance(e, httpx.TimeoutException):
        return "timeout: the server did not answer in time"
    return str(e)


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
    if not spec.local and (_force_offline or not online()):
        return False
    return _down_until.get(spec.label, 0) <= time.time()


def available(role: str) -> bool:
    return any(_usable(s) for s in chain(role))


_probe: dict[str, tuple[float, bool]] = {}


def reachable(spec: ModelSpec, ttl: float = 30.0, timeout: float = 0.8) -> bool:
    """Local servers only: a quick GET {base_url}/models, cached for ttl seconds, so the header badge does not claim a
    local model that is not running. Cloud models count as reachable while they have a key and are not cooling down."""
    if not spec.local:
        return True
    now = time.time()
    hit = _probe.get(spec.base_url)
    if hit and now - hit[0] < ttl:
        return hit[1]
    try:
        with httpx.Client(timeout=timeout) as client:
            ok = client.get(f"{spec.base_url}/models").status_code < 500
    except httpx.HTTPError:
        ok = False
    _probe[spec.base_url] = (now, ok)
    return ok


def mode(role: str = "main") -> str:
    """What would answer right now: 'cloud', 'local', or 'none' (no model: the person uses the forms)."""
    for s in chain(role):
        if _usable(s) and reachable(s):
            return "local" if s.local else "cloud"
    return "none"


def unavailable_reason(role: str) -> str:
    """Why no model of the role can be used right now (shown in the UI and the decision trace)."""
    parts = []
    for s in chain(role):
        if not s.configured:
            need = PROVIDERS[s.provider].get("key_env") or PROVIDERS[s.provider].get("base_env") or "base URL"
            parts.append(f"{s.label}: {need} not set")
        elif not s.local and (_force_offline or not online()):
            parts.append(f"{s.label}: offline (no internet)")
        elif _down_until.get(s.label, 0) > time.time():
            err = (_last.get(s.label) or {}).get("error") or "failed recently"
            parts.append(f"{s.label}: {err[:140]}")
    return "; ".join(parts) or f"no model configured for {role}"


def status() -> dict:
    out = {}
    for role in ROLES:
        out[role] = [{"model": s.label, "configured": s.configured, "local": s.local, "fallback": s.fallback,
                      "usable": _usable(s), "offline": not s.local and (_force_offline or not online()),
                      "last": _last.get(s.label)} for s in chain(role)]
    out["online"] = online()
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


def thinking_mode() -> str:
    """LLM_THINKING: off (default, fastest, no hidden tokens) | low | on (provider default)."""
    mode = os.environ.get("LLM_THINKING", "off").strip().lower()
    return mode if mode in ("off", "low", "on") else "off"


def _reasoning_variants(spec: ModelSpec) -> list[dict]:
    """Provider-specific ways to limit hidden "thinking", in order of preference.
    Reasoning tokens count against max_tokens, so with thinking on a small budget is spent before
    the visible answer starts (cut-off or empty replies). The last variant is always {} (no
    parameter) so a provider that rejects an option still answers."""
    mode = thinking_mode()
    if mode == "on":
        return [{}]
    if spec.provider == "zai":
        # GLM-4.5 ... GLM-5.2 can switch thinking off; GLM-5.3 refuses "disabled" -> low effort instead
        low = {"thinking": {"type": "enabled"}, "reasoning_effort": "low"}
        return ([{"thinking": {"type": "disabled"}}, low, {}] if mode == "off" else [low, {}])
    if spec.provider == "openrouter":
        return [{"reasoning": {"effort": "low", "exclude": True}}, {}]
    if spec.local:
        # Ollama's OpenAI-compatible endpoint: reasoning_effort "none" = no thinking (Qwen3 thinks by default);
        # llama.cpp accepts the same field; any server that rejects it gets the plain request
        return [{"reasoning_effort": "none" if mode == "off" else "low"}, {}]
    return [{}]


MAX_TOKENS_CAP = 16000


def call(spec: ModelSpec, messages: list[dict], tools: list[dict] | None = None, json_mode: bool = False,
         temperature: float = 0.2, max_tokens: int = 4000, timeout: float | None = None) -> Completion:
    base: dict[str, Any] = {"model": spec.model, "messages": messages, "temperature": temperature}
    if tools:
        base["tools"] = tools
        base["tool_choice"] = "auto"
    variants = _reasoning_variants(spec)
    use_json = json_mode
    t0 = time.time()
    data: dict | None = None
    budget = max_tokens
    for attempt in range(6):
        body = {**base, "max_tokens": budget, **variants[0]}
        if use_json:
            body["response_format"] = {"type": "json_object"}
        try:
            data = _post(spec, body, timeout or (LOCAL_LLM_TIMEOUT_S if spec.local else LLM_TIMEOUT_S))
        except LLMError as e:
            if "HTTP 400" not in str(e) and "HTTP 422" not in str(e):
                raise
            if len(variants) > 1:          # provider rejected the thinking option: try the next variant
                variants = variants[1:]
                continue
            if use_json:                   # provider without response_format support
                use_json = False
                continue
            raise
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        content, calls = _parse_message(msg)
        truncated = choice.get("finish_reason") == "length"
        broken_call = any(tc.error for tc in calls)
        if truncated and (not calls or broken_call) and budget < MAX_TOKENS_CAP:
            budget = min(MAX_TOKENS_CAP, budget * 3)   # answer was cut off: retry with a bigger budget
            continue
        break
    if not data or not data.get("choices"):
        raise LLMError(f"no choices in response: {str(data)[:200]}")
    choice = data["choices"][0]
    msg = choice.get("message") or {}
    content, calls = _parse_message(msg)
    if not content and not calls and choice.get("finish_reason") == "length":
        raise LLMError("output limit reached before any visible answer (hidden reasoning used the budget)")
    return Completion(content, calls, spec.label, int((time.time() - t0) * 1000), data.get("usage"), msg)


def chat(role: str, messages: list[dict], tools: list[dict] | None = None, json_mode: bool = False,
         temperature: float = 0.2, max_tokens: int = 4000) -> Completion:
    """Call the first usable model in the role's chain, failing over on errors."""
    errors = []
    for spec in chain(role):
        if not _usable(spec):
            continue
        try:
            c = call(spec, messages, tools, json_mode, temperature, max_tokens)
        except httpx.TimeoutException as e:
            _mark(spec, False, error=describe_error(e), cooldown=60)
            errors.append(f"{spec.label}: timeout")
        except httpx.TransportError as e:  # DNS, refused, no network
            _mark(spec, False, error=describe_error(e), cooldown=60)
            errors.append(f"{spec.label}: {describe_error(e)}")
        except LLMError as e:
            msg = str(e)
            if any(f"HTTP {c}" in msg for c in (400, 422)):
                # the provider rejected THIS request (content filter, bad input): the model is fine for everyone else,
                # so no cool-down; this request moves on to the next model
                cooldown = 0
            else:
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
    for role in ROLES:
        report[role] = []
        for spec in chain(role):
            entry: dict[str, Any] = {"model": spec.label, "configured": spec.configured}
            if spec.fallback:
                entry["fallback"] = spec.fallback
            if not spec.configured:
                entry["result"] = "missing API key or base URL"
            elif spec.label in seen:
                entry["result"] = "checked above"
            elif not spec.local and not online():
                entry["result"] = "offline: no internet connection"
            else:
                seen.add(spec.label)
                try:
                    c = call(spec, msgs, tool, max_tokens=800, timeout=45)
                    ok = any(tc.name == "ping" and tc.arguments.get("value") == 42 for tc in c.tool_calls)
                    entry.update({"result": "ok" if ok else "answered, but no correct tool call",
                                  "tool_calling": ok, "latency_ms": c.latency_ms})
                    _mark(spec, True, latency_ms=c.latency_ms)
                except Exception as e:  # report every failure kind
                    why = describe_error(e)
                    entry["result"] = (why if why.startswith(("offline", "timeout")) else f"error: {why}")[:300]
            report[role].append(entry)
    return report
