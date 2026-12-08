import inspect
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Generator, Optional

import requests
from google import genai
from google.genai import types

from core.config import (
    ANTHROPIC_API_KEY,
    GEMINI_API_KEY,
    OLLAMA_BASE_URL,
    OPENAI_API_KEY,
)
from core.logger import get_logger

log = get_logger("providers")


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


@dataclass
class ProviderResponse:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw: Any = None


def _py_type_to_json_schema(ann: Any) -> str:
    if ann in (int,):
        return "integer"
    if ann in (float,):
        return "number"
    if ann in (bool,):
        return "boolean"
    if ann in (list, tuple):
        return "array"
    if ann in (dict,):
        return "object"
    return "string"


# ==========================================
# ROBUST MULTI-PROVIDER FAILOVER & RETRY SYSTEM
# ==========================================

class ModelFailoverManager:
    """Manages primary & fallback models, exponential backoff with jitter, circuit breaker, and health state."""

    def __init__(self):
        # Default fallback chain for AI providers
        self.default_providers = [
            ("gemini", "gemini-3.5-flash-lite"),
            ("gemini", "gemini-3.5-flash"),
            ("gemini", "gemini-2.5-pro"),
            ("openai", "gpt-4o-mini"),
            ("openai", "gpt-4o"),
            ("anthropic", "claude-3-5-sonnet-latest"),
            ("ollama", "qwen2.5-coder:7b"),
            ("ollama", "llama3.1:8b"),
        ]
        self.provider_health: dict[str, dict] = {} # provider:model -> {"failures": int, "blocked_until": float}

    def _is_healthy(self, provider: str, model: str) -> bool:
        key = f"{provider}:{model}"
        st = self.provider_health.get(key)
        if not st:
            return True
        if time.time() < st.get("blocked_until", 0):
            return False
        return True

    def _mark_failure(self, provider: str, model: str):
        key = f"{provider}:{model}"
        st = self.provider_health.setdefault(key, {"failures": 0, "blocked_until": 0})
        st["failures"] += 1
        # Exponential backoff block: 10s, 30s, 60s max
        block_duration = min(10 * (2 ** (st["failures"] - 1)), 60)
        st["blocked_until"] = time.time() + block_duration
        log.warning("Provider %s model %s marked unhealthy (failures: %d). Blocked for %ds.", provider, model, st["failures"], block_duration)

    def _mark_success(self, provider: str, model: str):
        key = f"{provider}:{model}"
        if key in self.provider_health:
            self.provider_health[key]["failures"] = 0
            self.provider_health[key]["blocked_until"] = 0


failover_manager = ModelFailoverManager()


def function_to_tool_schema(fn: Callable) -> dict:
    sig = inspect.signature(fn)
    props = {}
    required = []
    for pname, param in sig.parameters.items():
        ptype = _py_type_to_json_schema(param.annotation)
        props[pname] = {"type": ptype, "description": pname}
        if param.default is inspect.Parameter.empty:
            required.append(pname)
    return {
        "name": fn.__name__,
        "description": (inspect.getdoc(fn) or fn.__name__).strip()[:500],
        "parameters": {
            "type": "object",
            "properties": props,
            "required": required,
        },
    }


def list_available_models() -> list[dict]:
    models = [
        {"provider": "gemini", "model": "gemini-3.5-flash-lite", "label": "Gemini 3.5 Flash Lite (Fast)", "configured": bool(GEMINI_API_KEY)},
        {"provider": "gemini", "model": "gemini-3.5-flash", "label": "Gemini 3.5 Flash (Balanced)", "configured": bool(GEMINI_API_KEY)},
        {"provider": "gemini", "model": "gemini-2.5-pro", "label": "Gemini 2.5 Pro (Deep Reasoning)", "configured": bool(GEMINI_API_KEY)},
        {"provider": "openai", "model": "gpt-4o-mini", "label": "OpenAI GPT-4o Mini", "configured": bool(OPENAI_API_KEY)},
        {"provider": "openai", "model": "gpt-4o", "label": "OpenAI GPT-4o", "configured": bool(OPENAI_API_KEY)},
        {"provider": "anthropic", "model": "claude-3-5-sonnet-latest", "label": "Claude 3.5 Sonnet", "configured": bool(ANTHROPIC_API_KEY)},
        {"provider": "anthropic", "model": "claude-3-5-haiku-latest", "label": "Claude 3.5 Haiku", "configured": bool(ANTHROPIC_API_KEY)},
        {"provider": "ollama", "model": "qwen2.5-coder:7b", "label": "Ollama Local (qwen2.5-coder:7b)", "configured": True},
        {"provider": "ollama", "model": "llama3.1:8b", "label": "Ollama Local (llama3.1:8b)", "configured": True},
    ]
    # Also dynamically discover installed Ollama models if Ollama is running
    try:
        r = requests.get(f"{OLLAMA_BASE_URL}/api/tags", timeout=1.2)
        if r.ok:
            installed = [m.get("name") for m in r.json().get("models", []) if m.get("name")]
            existing = {m["model"] for m in models if m["provider"] == "ollama"}
            for name in installed:
                if name not in existing:
                    models.append({"provider": "ollama", "model": name, "label": f"Ollama Local ({name})", "configured": True})
    except Exception:
        pass
    return models


class UnifiedProvider:
    """Unified interface for Gemini, OpenAI, Anthropic, and Ollama with tool calling."""

    def __init__(self, provider: str = "gemini", model: str = "gemini-3.5-flash-lite"):
        self.provider = (provider or "gemini").strip().lower()
        self.model = (model or "gemini-3.5-flash-lite").strip()

    def generate(
        self,
        system_instruction: str,
        messages: list[dict],
        tools: list[Callable],
        on_token: Optional[Callable[[str], None]] = None,
        extra_parts: Optional[list[Any]] = None,
    ) -> ProviderResponse:
        schemas = [function_to_tool_schema(t) for t in tools]
        if self.provider == "gemini":
            return self._call_gemini(system_instruction, messages, tools, on_token, extra_parts)
        if self.provider == "openai":
            return self._call_openai(system_instruction, messages, schemas, on_token)
        if self.provider == "anthropic":
            return self._call_anthropic(system_instruction, messages, schemas, on_token)
        if self.provider == "ollama":
            return self._call_ollama(system_instruction, messages, schemas, on_token)
        raise ValueError(f"Unsupported provider: {self.provider}")

    def _call_gemini(
        self,
        system_instruction: str,
        messages: list[dict],
        tools: list[Callable],
        on_token: Optional[Callable[[str], None]],
        extra_parts: Optional[list[Any]],
    ) -> ProviderResponse:
        if not GEMINI_API_KEY:
            raise RuntimeError("GEMINI_API_KEY is not configured in .env")
        client = genai.Client(api_key=GEMINI_API_KEY)

        contents = []
        for idx, msg in enumerate(messages):
            role = "model" if msg.get("role") == "assistant" else "user"
            parts = []
            if msg.get("content"):
                parts.append(types.Part.from_text(text=str(msg["content"])))
            if msg.get("raw_parts"):
                parts.extend(msg["raw_parts"])
            elif msg.get("tool_calls"):
                for tc in msg["tool_calls"]:
                    parts.append(types.Part.from_function_call(name=tc["name"], args=tc.get("args", {})))
            if msg.get("tool_results"):
                role = "user"
                for tr in msg["tool_results"]:
                    parts.append(
                        types.Part.from_function_response(
                            name=tr["name"],
                            response={"result": str(tr["output"])},
                        )
                    )
            if idx == len(messages) - 1 and extra_parts:
                parts.extend(extra_parts)
            if parts:
                contents.append(types.Content(role=role, parts=parts))

        fn_decls = []
        for fn in tools:
            sc = function_to_tool_schema(fn)
            fn_decls.append(
                types.FunctionDeclaration(
                    name=sc["name"],
                    description=sc["description"],
                    parameters=sc["parameters"],
                )
            )

        cfg = types.GenerateContentConfig(
            system_instruction=system_instruction,
            tools=[types.Tool(function_declarations=fn_decls)] if fn_decls else None,
            temperature=0.15,
        )

        # Use streaming so tokens appear live when text is produced
        full_text = []
        tool_calls = []
        raw_parts = []
        stream = client.models.generate_content_stream(model=self.model, contents=contents, config=cfg)
        for chunk in stream:
            if chunk.candidates:
                for part in (chunk.candidates[0].content.parts or []):
                    raw_parts.append(part)
                    if getattr(part, "text", None):
                        full_text.append(part.text)
                        if on_token:
                            on_token(part.text)
                    if getattr(part, "function_call", None):
                        fc = part.function_call
                        tool_calls.append(
                            ToolCall(
                                id=f"call_{len(tool_calls)}_{fc.name}",
                                name=fc.name,
                                args=dict(fc.args or {}),
                            )
                        )
        return ProviderResponse(text="".join(full_text), tool_calls=tool_calls, raw=raw_parts)

    def _call_openai(
        self,
        system_instruction: str,
        messages: list[dict],
        schemas: list[dict],
        on_token: Optional[Callable[[str], None]],
    ) -> ProviderResponse:
        if not OPENAI_API_KEY:
            raise RuntimeError("OPENAI_API_KEY is not configured in .env")

        oai_msgs = [{"role": "system", "content": system_instruction}]
        for m in messages:
            if m.get("tool_results"):
                for tr in m["tool_results"]:
                    oai_msgs.append({"role": "tool", "tool_call_id": tr["id"], "content": str(tr["output"])})
            elif m.get("tool_calls"):
                oai_msgs.append({
                    "role": "assistant",
                    "content": m.get("content") or None,
                    "tool_calls": [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {"name": tc["name"], "arguments": json.dumps(tc.get("args", {}))},
                        }
                        for tc in m["tool_calls"]
                    ],
                })
            else:
                oai_msgs.append({"role": m.get("role", "user"), "content": str(m.get("content", ""))})

        oai_tools = [{"type": "function", "function": s} for s in schemas]
        res = requests.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {OPENAI_API_KEY}", "Content-Type": "application/json"},
            json={"model": self.model, "messages": oai_msgs, "tools": oai_tools, "temperature": 0.15},
            timeout=60,
        )
        res.raise_for_status()
        msg = res.json()["choices"][0]["message"]
        text = msg.get("content") or ""
        if text and on_token:
            on_token(text)
        tcalls = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function", {})
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except Exception:
                args = {}
            tcalls.append(ToolCall(id=tc.get("id", fn.get("name", "")), name=fn.get("name", ""), args=args))
        return ProviderResponse(text=text, tool_calls=tcalls)

    def _call_anthropic(
        self,
        system_instruction: str,
        messages: list[dict],
        schemas: list[dict],
        on_token: Optional[Callable[[str], None]],
    ) -> ProviderResponse:
        if not ANTHROPIC_API_KEY:
            raise RuntimeError("ANTHROPIC_API_KEY is not configured in .env")

        ant_msgs = []
        for m in messages:
            if m.get("tool_results"):
                ant_msgs.append({
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": tr["id"], "content": str(tr["output"])}
                        for tr in m["tool_results"]
                    ],
                })
            elif m.get("tool_calls"):
                blocks = []
                if m.get("content"):
                    blocks.append({"type": "text", "text": m["content"]})
                for tc in m["tool_calls"]:
                    blocks.append({"type": "tool_use", "id": tc["id"], "name": tc["name"], "input": tc.get("args", {})})
                ant_msgs.append({"role": "assistant", "content": blocks})
            else:
                ant_msgs.append({"role": m.get("role", "user"), "content": str(m.get("content", ""))})

        ant_tools = [
            {"name": s["name"], "description": s["description"], "input_schema": s["parameters"]}
            for s in schemas
        ]
        res = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": ANTHROPIC_API_KEY,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            },
            json={
                "model": self.model,
                "max_tokens": 4096,
                "system": system_instruction,
                "messages": ant_msgs,
                "tools": ant_tools,
                "temperature": 0.15,
            },
            timeout=60,
        )
        res.raise_for_status()
        data = res.json()
        text_parts = []
        tcalls = []
        for block in data.get("content", []):
            if block.get("type") == "text":
                t = block.get("text", "")
                text_parts.append(t)
                if t and on_token:
                    on_token(t)
            elif block.get("type") == "tool_use":
                tcalls.append(ToolCall(id=block["id"], name=block["name"], args=block.get("input") or {}))
        return ProviderResponse(text="".join(text_parts), tool_calls=tcalls)

    def _call_ollama(
        self,
        system_instruction: str,
        messages: list[dict],
        schemas: list[dict],
        on_token: Optional[Callable[[str], None]],
    ) -> ProviderResponse:
        ol_msgs = [{"role": "system", "content": system_instruction}]
        for m in messages:
            if m.get("tool_results"):
                for tr in m["tool_results"]:
                    ol_msgs.append({"role": "tool", "content": str(tr["output"])})
            else:
                ol_msgs.append({"role": m.get("role", "user"), "content": str(m.get("content", ""))})

        ol_tools = [{"type": "function", "function": s} for s in schemas]
        res = requests.post(
            f"{OLLAMA_BASE_URL}/api/chat",
            json={"model": self.model, "messages": ol_msgs, "tools": ol_tools, "stream": False},
            timeout=90,
        )
        res.raise_for_status()
        msg = res.json().get("message", {})
        text = msg.get("content") or ""
        if text and on_token:
            on_token(text)
        tcalls = []
        for idx, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function", {})
            tcalls.append(ToolCall(id=f"ollama_{idx}", name=fn.get("name", ""), args=fn.get("arguments") or {}))
        return ProviderResponse(text=text, tool_calls=tcalls)


def generate_with_failover(
    system_instruction: str,
    messages: list[dict],
    tools: list[Callable],
    preferred_provider: str = "gemini",
    preferred_model: str = "gemini-3.5-flash-lite",
    on_token: Optional[Callable[[str], None]] = None,
    extra_parts: Optional[list[Any]] = None,
) -> tuple[ProviderResponse, str, str]:
    """Tries the preferred provider/model. If 503/429/connection error occurs, automatically fails over across fallback chain with exponential backoff and jitter."""
    candidates = [(preferred_provider, preferred_model)]
    for prov, mdl in failover_manager.default_providers:
        if (prov, mdl) not in candidates and failover_manager._is_healthy(prov, mdl):
            candidates.append((prov, mdl))

    last_err = None
    for prov, mdl in candidates:
        if not failover_manager._is_healthy(prov, mdl):
            continue

        for attempt in range(1, 3):
            try:
                llm = UnifiedProvider(provider=prov, model=mdl)
                resp = llm.generate(
                    system_instruction=system_instruction,
                    messages=messages,
                    tools=tools,
                    on_token=on_token,
                    extra_parts=extra_parts if (prov == preferred_provider and mdl == preferred_model) else None,
                )
                failover_manager._mark_success(prov, mdl)
                if (prov, mdl) != (preferred_provider, preferred_model):
                    emit_event_msg = f"🔄 প্রাইমারি মডেল ({preferred_provider}/{preferred_model}) ব্যাঘাত ঘটায় স্বয়ংক্রিয়ভাবে ফলব্যাক মডেল ({prov}/{mdl})-এ সুইচ করা হয়েছে।"
                    log.info(emit_event_msg)
                return resp, prov, mdl
            except Exception as e:
                err_str = str(e)
                last_err = e
                log.warning("Provider %s model %s failed (attempt %d/2): %s", prov, mdl, attempt, err_str)
                
                is_transient = any(code in err_str for code in ["503", "429", "500", "502", "504", "UNAVAILABLE", "timeout", "ConnectionError"])
                if is_transient and attempt < 2:
                    import random
                    sleep_time = (2 ** attempt) + random.uniform(0.1, 0.8)
                    time.sleep(sleep_time)
                else:
                    failover_manager._mark_failure(prov, mdl)
                    break

    raise RuntimeError(f"All AI providers and failover models failed. Last error: {last_err}")
