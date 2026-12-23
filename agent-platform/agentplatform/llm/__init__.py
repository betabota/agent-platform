"""LLM providers (§13). 'offline' is deterministic and needs no network or key."""
from __future__ import annotations

from dataclasses import dataclass

import httpx

from ..config import get_settings
from ..errors import AgentError
from ..security import mask_secrets


@dataclass
class LLMResult:
    text: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0


class LLMProvider:
    name = "base"
    generative = False

    def complete(self, system: str, prompt: str, *, max_tokens: int = 2000) -> LLMResult:
        raise NotImplementedError


class OfflineProvider(LLMProvider):
    """No model: agents fall back to their deterministic logic. Returns an empty completion."""

    name = "offline"

    def complete(self, system: str, prompt: str, *, max_tokens: int = 2000) -> LLMResult:
        return LLMResult(text="", model="offline", tokens_in=len(prompt) // 4, tokens_out=0)


def _post(url: str, headers: dict, body: dict) -> dict:
    cfg = get_settings()
    try:
        r = httpx.post(url, headers=headers, json=body, timeout=cfg.llm_timeout_s)
    except httpx.TimeoutException as e:
        raise AgentError("timeout", "llm_timeout", "délai LLM dépassé") from e
    except httpx.TransportError as e:
        raise AgentError("transient", "llm_transport", str(e)) from e
    if r.status_code in (429, 500, 502, 503, 504):
        raise AgentError("transient", f"llm_http_{r.status_code}", r.text[:200])
    if r.status_code >= 400:
        raise AgentError("permanent", f"llm_http_{r.status_code}", r.text[:200])
    return r.json()


class OpenAICompatible(LLMProvider):
    name = "openai"
    generative = True

    def complete(self, system: str, prompt: str, *, max_tokens: int = 2000) -> LLMResult:
        cfg = get_settings()
        base = (cfg.llm_base_url or "https://api.openai.com/v1").rstrip("/")
        data = _post(f"{base}/chat/completions", {"Authorization": f"Bearer {cfg.llm_api_key}"}, {
            "model": cfg.llm_model or "gpt-4o-mini", "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": mask_secrets(prompt)}],
        })
        usage = data.get("usage", {})
        return LLMResult(data["choices"][0]["message"]["content"] or "", data.get("model", cfg.llm_model),
                         usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0))


class Anthropic(LLMProvider):
    name = "anthropic"
    generative = True

    def complete(self, system: str, prompt: str, *, max_tokens: int = 2000) -> LLMResult:
        cfg = get_settings()
        base = (cfg.llm_base_url or "https://api.anthropic.com").rstrip("/")
        data = _post(f"{base}/v1/messages",
                     {"x-api-key": cfg.llm_api_key, "anthropic-version": "2023-06-01"},
                     {"model": cfg.llm_model or "claude-3-5-sonnet-latest", "max_tokens": max_tokens,
                      "system": system, "messages": [{"role": "user", "content": mask_secrets(prompt)}]})
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        usage = data.get("usage", {})
        return LLMResult(text, data.get("model", cfg.llm_model), usage.get("input_tokens", 0),
                         usage.get("output_tokens", 0))


PROVIDERS = {"offline": OfflineProvider, "openai": OpenAICompatible, "anthropic": Anthropic}


def get_provider(name: str | None = None) -> LLMProvider:
    name = name or get_settings().llm_provider
    if name not in PROVIDERS:
        raise AgentError("permanent", "llm_unknown_provider", f"fournisseur LLM inconnu : {name}")
    if name != "offline" and not get_settings().llm_api_key:
        raise AgentError("permanent", "llm_no_key", f"clé API manquante pour {name} (AP_LLM_API_KEY)")
    return PROVIDERS[name]()
