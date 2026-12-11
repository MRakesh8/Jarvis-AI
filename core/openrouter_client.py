"""OpenRouter multi-model free fallback client adapted from FatihMakes/Mark-XXXIX-OR."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
API_KEY_PATH = ROOT_DIR / "config" / "api_keys.json"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

TEXT_MODELS: list[str] = [
    "nvidia/nemotron-3-super-120b-a12b:free",
    "nousresearch/hermes-3-llama-3.1-405b:free",
    "minimax/minimax-m2.5:free",
    "meta-llama/llama-3.3-70b-instruct:free",
    "qwen/qwen3-next-80b-a3b-instruct:free",
    "qwen/qwen3-coder:free",
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "google/gemma-3-27b-it:free",
    "arcee-ai/trinity-large-preview:free",
    "z-ai/glm-4.5-air:free",
    "nvidia/nemotron-3-nano-30b-a3b:free",
    "google/gemma-3-12b-it:free",
    "nvidia/nemotron-nano-12b-v2-vl:free",
    "nvidia/nemotron-nano-9b-v2:free",
    "google/gemma-3-4b-it:free",
    "meta-llama/llama-3.2-3b-instruct:free",
]

VISION_MODELS: list[str] = [
    "nvidia/nemotron-nano-12b-v2-vl:free",
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "google/gemma-3n-e4b-it:free",
    "meta-llama/llama-3.3-70b-instruct:free",
]


def load_openrouter_key(api_key_path: Path | None = None) -> str:
    path = api_key_path or API_KEY_PATH
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            return str(data.get("openrouter_api_key") or "").strip()
    except Exception:
        pass
    return ""


def is_configured(api_key_path: Path | None = None) -> bool:
    return bool(load_openrouter_key(api_key_path))


def chat(
    prompt: str,
    system: str = "",
    models: list[str] | None = None,
    timeout_s: float = 20.0,
    max_attempts: int = 5,
    api_key_path: Path | None = None,
) -> dict[str, Any]:
    """Query OpenRouter rotating through free models on transient failures/rate-limits."""
    key = load_openrouter_key(api_key_path)
    if not key:
        return {"ok": False, "error": "openrouter_api_key not configured in config/api_keys.json"}

    messages: list[dict[str, str]] = []
    if system.strip():
        messages.append({"role": "system", "content": system.strip()})
    messages.append({"role": "user", "content": str(prompt or "").strip()})

    ladder = (models or TEXT_MODELS)[: max(1, max_attempts)]
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "X-Title": "JARVIS AI Custom Edition",
    }

    last_err = "No models attempted"
    for model in ladder:
        try:
            resp = httpx.post(
                OPENROUTER_URL,
                headers=headers,
                json={"model": model, "messages": messages},
                timeout=timeout_s,
            )
            if resp.status_code == 200:
                payload = resp.json()
                text = (
                    ((payload.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                ).strip()
                if text:
                    return {"ok": True, "text": text, "model": model}
                last_err = f"{model}: empty response"
            else:
                last_err = f"{model}: HTTP {resp.status_code}"
        except Exception as exc:
            last_err = f"{model}: {exc}"

    return {"ok": False, "error": last_err}


def analyze_image(
    image_bytes: bytes,
    prompt: str = "Describe what is visible in this image.",
    mime_type: str = "image/jpeg",
    models: list[str] | None = None,
    timeout_s: float = 25.0,
    api_key_path: Path | None = None,
) -> dict[str, Any]:
    """Analyze an image using OpenRouter free vision models with rotation fallback."""
    key = load_openrouter_key(api_key_path)
    if not key:
        return {"ok": False, "error": "openrouter_api_key not configured in config/api_keys.json"}

    b64 = base64.b64encode(image_bytes).decode("ascii")
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64}"}},
            ],
        }
    ]
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "X-Title": "JARVIS AI Custom Edition",
    }
    last_err = "No vision models attempted"
    for model in (models or VISION_MODELS):
        try:
            resp = httpx.post(
                OPENROUTER_URL,
                headers=headers,
                json={"model": model, "messages": messages},
                timeout=timeout_s,
            )
            if resp.status_code == 200:
                payload = resp.json()
                text = (
                    ((payload.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                ).strip()
                if text:
                    return {"ok": True, "text": text, "model": model}
                last_err = f"{model}: empty response"
            else:
                last_err = f"{model}: HTTP {resp.status_code}"
        except Exception as exc:
            last_err = f"{model}: {exc}"

    return {"ok": False, "error": last_err}
