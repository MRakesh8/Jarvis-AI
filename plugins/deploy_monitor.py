"""
plugins/deploy_monitor.py — Vercel & Render Deployment Monitor and Error Doctor.

Checks deployment status on Vercel and Render, fetches failed build/deploy logs,
diagnoses errors using `core.gemini`, checks live URLs, and triggers redeploys.
"""
from __future__ import annotations

import os
import threading
from typing import Any

import requests

from core import gemini
from memory.config_manager import get_plugin_config

PLUGIN = {
    "name": "deploy_monitor",
    "description": (
        "Monitor and troubleshoot Vercel and Render deployments. Use to check deployment status, "
        "diagnose Vercel or Render build/runtime errors from API logs or pasted error text, "
        "redeploy a service, or check if a live URL is healthy."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["status", "diagnose", "redeploy", "check_url"],
                "description": (
                    "status = list recent Vercel deployments and Render services; "
                    "diagnose = analyze failed deployment logs or pasted error text and suggest exact fix; "
                    "redeploy = trigger a Render deploy hook or Vercel redeploy; "
                    "check_url = ping a live deployment URL."
                ),
            },
            "platform": {
                "type": "STRING",
                "enum": ["vercel", "render", "all"],
                "description": "Target platform (default: all).",
            },
            "error_log": {
                "type": "STRING",
                "description": "Optional pasted build/runtime error log to diagnose directly.",
            },
            "service_id": {
                "type": "STRING",
                "description": "Vercel deployment/project ID or Render service ID (for redeploy/diagnose).",
            },
            "url": {
                "type": "STRING",
                "description": "Live URL to check (for check_url).",
            },
        },
        "required": ["action"],
    },
}

PLUGIN_SETTINGS = {
    "namespace": "deploy_monitor",
    "title": "Vercel & Render Monitor",
    "fields": [
        {"key": "vercel_token", "label": "Vercel API Token", "secret": True},
        {"key": "render_api_key", "label": "Render API Key", "secret": True},
        {"key": "render_deploy_hook", "label": "Render Deploy Hook URL (optional)", "secret": True},
    ],
}


def _cfg() -> dict[str, Any]:
    return get_plugin_config("deploy_monitor") or {}


def _vercel_token() -> str:
    return str(_cfg().get("vercel_token") or os.environ.get("VERCEL_TOKEN") or "").strip()


def _render_key() -> str:
    return str(_cfg().get("render_api_key") or os.environ.get("RENDER_API_KEY") or "").strip()


def _show(player, title: str, text: str) -> None:
    if player is not None:
        try:
            player.show_content(title, text)
        except Exception:
            pass


def _log(player, text: str) -> None:
    if player is not None:
        try:
            player.write_log(f"JARVIS [Deploy]: {text}")
        except Exception:
            pass


def _fetch_vercel_deployments(limit: int = 5) -> list[dict]:
    tok = _vercel_token()
    if not tok:
        return []
    r = requests.get(
        f"https://api.vercel.com/v6/deployments?limit={limit}",
        headers={"Authorization": f"Bearer {tok}"},
        timeout=12,
    )
    if r.status_code != 200:
        raise RuntimeError(f"Vercel API {r.status_code}: {r.text[:200]}")
    return r.json().get("deployments", [])


def _fetch_render_services(limit: int = 8) -> list[dict]:
    key = _render_key()
    if not key:
        return []
    r = requests.get(
        f"https://api.render.com/v1/services?limit={limit}",
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
        timeout=12,
    )
    if r.status_code != 200:
        raise RuntimeError(f"Render API {r.status_code}: {r.text[:200]}")
    return r.json() if isinstance(r.json(), list) else []


def _diagnose_worker(platform: str, error_log: str, service_id: str, player) -> None:
    try:
        collected = error_log.strip()
        if not collected and platform in ("vercel", "all") and _vercel_token():
            deps = _fetch_vercel_deployments(5)
            failed = next((d for d in deps if str(d.get("state", "")).upper() in ("ERROR", "CANCELED")), None)
            if failed:
                did = failed.get("uid") or service_id
                ev = requests.get(
                    f"https://api.vercel.com/v2/deployments/{did}/events",
                    headers={"Authorization": f"Bearer {_vercel_token()}"},
                    timeout=12,
                )
                if ev.status_code == 200 and isinstance(ev.json(), list):
                    lines = [str(e.get("payload", {}).get("text") or e.get("text") or "") for e in ev.json()[-60:]]
                    collected = f"Vercel failed deployment {failed.get('name')} ({did}):\n" + "\n".join(lines)

        if not collected and platform in ("render", "all") and _render_key():
            svcs = _fetch_render_services(5)
            target_id = service_id or (svcs[0].get("service", {}).get("id") if svcs else "")
            if target_id:
                dr = requests.get(
                    f"https://api.render.com/v1/services/{target_id}/deploys?limit=3",
                    headers={"Authorization": f"Bearer {_render_key()}"},
                    timeout=12,
                )
                if dr.status_code == 200:
                    collected = f"Render recent deploys for {target_id}:\n{dr.text[:3500]}"

        if not collected:
            _show(player, "DEPLOY DIAGNOSIS", "No failed logs found. Paste the error log or add your Vercel/Render token in Settings -> Plugins.")
            return

        prompt = (
            "You are a DevOps & Cloud Deployment expert (Vercel, Render, Node.js, Python, Docker).\n"
            "Diagnose this deployment error and give:\n"
            "1. Root Cause (exact line/config issue)\n"
            "2. Exact Fix (commands or file edits)\n"
            "3. Prevention Check before next push\n\n"
            f"Log:\n{collected[:5000]}"
        )
        advice = gemini.text(prompt, tier=gemini.SMART, timeout_ms=45_000) or collected[:2000]
        _show(player, "DEPLOYMENT ERROR DIAGNOSIS", advice)
        _log(player, "Deployment diagnosis ready on screen.")
    except Exception as exc:
        _log(player, f"Diagnosis error: {exc}")


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        p = dict(parameters or {})
        action = str(p.get("action") or "status").strip().lower()
        platform = str(p.get("platform") or "all").strip().lower()
        error_log = str(p.get("error_log") or "")
        service_id = str(p.get("service_id") or "").strip()

        if action == "check_url":
            url = str(p.get("url") or "").strip()
            if not url:
                return "Provide a URL to check."
            if not url.startswith("http"):
                url = "https://" + url
            r = requests.get(url, timeout=10)
            ms = int(r.elapsed.total_seconds() * 1000)
            return f"{url} responded with HTTP {r.status_code} in {ms} ms."

        if action == "status":
            sections = []
            if platform in ("vercel", "all"):
                if _vercel_token():
                    deps = _fetch_vercel_deployments(5)
                    lines = [f"- {d.get('name')} [{d.get('state')}] https://{d.get('url')}" for d in deps]
                    sections.append("=== VERCEL DEPLOYMENTS ===\n" + ("\n".join(lines) or "(none)"))
                else:
                    sections.append("=== VERCEL ===\nNot configured (add vercel_token in Plugin Settings).")

            if platform in ("render", "all"):
                if _render_key():
                    svcs = _fetch_render_services(8)
                    lines = []
                    for item in svcs:
                        s = item.get("service", item)
                        lines.append(f"- {s.get('name')} ({s.get('id')}) [{s.get('suspended', 'active')}]")
                    sections.append("=== RENDER SERVICES ===\n" + ("\n".join(lines) or "(none)"))
                else:
                    sections.append("=== RENDER ===\nNot configured (add render_api_key in Plugin Settings).")

            report = "\n\n".join(sections)
            _show(player, "DEPLOYMENT STATUS", report)
            return "Fetched your Vercel and Render status; details are on screen."

        if action == "diagnose":
            threading.Thread(
                target=_diagnose_worker,
                args=(platform, error_log, service_id, player),
                daemon=True,
            ).start()
            return "Diagnosing the deployment error now; the root cause and fix will appear on screen."

        if action == "redeploy":
            hook = str(_cfg().get("render_deploy_hook") or "").strip()
            if platform == "render" and hook:
                r = requests.post(hook, timeout=12)
                return f"Triggered Render deploy hook (HTTP {r.status_code})."
            if platform == "render" and _render_key() and service_id:
                r = requests.post(
                    f"https://api.render.com/v1/services/{service_id}/deploys",
                    headers={"Authorization": f"Bearer {_render_key()}"},
                    json={},
                    timeout=12,
                )
                return f"Render redeploy response: HTTP {r.status_code}."
            return "Configure render_deploy_hook or provide platform='render' with service_id to redeploy."

        return f"Unknown deploy_monitor action '{action}'."
    except Exception as exc:
        return f"Deploy monitor error: {exc}"
