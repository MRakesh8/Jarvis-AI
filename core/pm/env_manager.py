"""
core/pm/env_manager.py — Antigravity environment manager.

Discovers and records the actual available development environment.
Does NOT invent capabilities. Only records what is confirmed.

Verified capabilities in this installation:
  - Direct file read/write (write_file, edit_file)
  - Shell/PowerShell execution (run_command)
  - Web search (search_web)
  - Browser automation (browser subagent)
  - Subagent delegation (invoke_subagent)
  - Workflow orchestration (run_workflow)
  - AGY CLI (C:\\Users\\rakes\\.gemini\\bin\\agy.exe v1.5.18)
  - Python 3.13.14 + .venv
  - Git 2.52.0
  - Node.js 24.14.0 / npm 11.9.0
  - Antigravity Desktop (running)
  - Antigravity IDE (v2.8.0 installed)

NOT available:
  - GUI automation (no pyautogui from agent context)
  - Direct Antigravity GUI control (no click/type into UI)
  - AGY CLI conversation management (not verified for task submission)
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Optional

from core.pm.store import PMStore


# Verified environment data (from Phase 0 discovery)
_VERIFIED_ENV = {
    "name":            "Antigravity Agent + Shell",
    "type":            "STANDARD_ANTIGRAVITY",
    "version":         "Current session",
    "description":     "Antigravity agent with direct file/shell/subagent access",
    "capabilities": {
        "file_read_write":    True,
        "shell_execution":    True,
        "web_search":         True,
        "browser_automation": True,
        "subagent_delegation":True,
        "workflow_orchestration": True,
        "agy_cli":            True,
        "python_execution":   True,
        "git":                True,
        "nodejs":             True,
        "gui_click_type":     False,
        "antigravity_gui_control": False,
    },
    "tools": {
        "agy_cli":   r"C:\Users\rakes\.gemini\bin\agy.exe",
        "agy_ver":   "1.5.18",
        "python":    "3.13.14",
        "git":       "2.52.0",
        "nodejs":    "24.14.0",
        "ide_path":  r"C:\Users\rakes\AppData\Local\Programs\Antigravity IDE\Antigravity IDE.exe",
        "ide_ver":   "2.8.0",
    },
    "limitations": [
        "No GUI automation (cannot click/type into desktop applications from agent context)",
        "No direct Antigravity GUI control — executes prompts via direct file + shell tools",
        "No git repository in JARVIS project (not initialized)",
        "JarvisProjects directory does not exist on Desktop — using pm_projects/ in app root",
    ],
    "execution_method": "Direct: write files, run shell commands, delegate to subagents",
    "workspace":        r"D:\Apps\Jarvis AI",
}


class EnvManager:
    """Manages and records the development environment for a project."""

    def __init__(self, store: PMStore):
        self.store = store

    def setup_environment(self, mode: str = "AUTO_DETECT") -> dict:
        """
        Set up the environment for a project.

        mode options (only AUTO_DETECT and STANDARD_ANTIGRAVITY are real):
          AUTO_DETECT       — select best available (always chooses STANDARD_ANTIGRAVITY)
          STANDARD_ANTIGRAVITY — Antigravity agent + shell execution
          MANUAL            — user will execute prompts manually

        Returns the environment dict saved to the project.
        """
        if mode in ("AUTO_DETECT", "STANDARD_ANTIGRAVITY"):
            env = dict(_VERIFIED_ENV)
            env["selected_mode"] = mode
        elif mode == "MANUAL":
            env = {
                "name":             "Manual",
                "type":             "MANUAL",
                "description":      "User executes generated prompts manually",
                "capabilities":     {k: False for k in _VERIFIED_ENV["capabilities"]},
                "execution_method": "Manual: prompts saved to files for user execution",
                "limitations":      ["All execution is manual"],
                "selected_mode":    "MANUAL",
            }
        else:
            env = dict(_VERIFIED_ENV)
            env["selected_mode"] = "AUTO_DETECT"

        self.store.update_project(environment=env)
        return env

    def get_environment(self) -> dict:
        project = self.store.load_project()
        env = project.get("environment", {})
        if not env:
            return self.setup_environment()
        return env

    def can(self, capability: str) -> bool:
        """Check if a specific capability is available."""
        env = self.get_environment()
        return bool(env.get("capabilities", {}).get(capability, False))

    def describe(self) -> str:
        """Return a human-readable description of the environment."""
        env = self.get_environment()
        caps = env.get("capabilities", {})
        yes  = [k for k, v in caps.items() if v]
        no   = [k for k, v in caps.items() if not v]
        lines = [
            f"**Environment:** {env.get('name', 'Unknown')}",
            f"**Type:** {env.get('type', 'Unknown')}",
            f"**Execution:** {env.get('execution_method', '')}",
            "",
            "**Available capabilities:**",
        ] + [f"  ✅ {c}" for c in yes] + [
            "",
            "**NOT available:**",
        ] + [f"  ❌ {c}" for c in no]
        if env.get("limitations"):
            lines += ["", "**Limitations:**"] + [f"  ⚠️ {l}" for l in env["limitations"]]
        return "\n".join(lines)

    @staticmethod
    def list_environments() -> list:
        """Return the list of genuine available environments (only one here)."""
        return [
            {
                "name":        "Standard Antigravity (Recommended)",
                "type":        "STANDARD_ANTIGRAVITY",
                "description": "Antigravity agent with direct file/shell/subagent execution",
                "status":      "ACTIVE",
                "recommended": True,
                "reason":      "This IS the Antigravity agent — direct execution is fastest and most reliable",
            }
        ]
