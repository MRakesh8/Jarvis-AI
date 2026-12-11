"""
core/pm/verification_engine.py — Post-task verification & acceptance evaluation.

After each task:
  1. Inspects changed files (existence, non-empty, Python syntax via py_compile).
  2. Runs task-specific or project-wide verification/test commands.
  3. Captures stdout, stderr, exit codes, and duration.
  4. Evaluates acceptance criteria against observed evidence.
"""
from __future__ import annotations

import py_compile
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


class VerificationEngine:
    """Runs implementation inspection, verification commands, and acceptance checks."""

    def __init__(
        self,
        *,
        workdir: Optional[str] = None,
        default_verify_cmd: Optional[List[str]] = None,
        regression_cmd: Optional[List[str]] = None,
        timeout_sec: int = 120,
    ):
        self.workdir = workdir
        self.default_verify_cmd = list(default_verify_cmd) if default_verify_cmd else None
        self.regression_cmd = list(regression_cmd) if regression_cmd else None
        self.timeout_sec = max(5, int(timeout_sec))

    def inspect_files(self, files_changed: List[str]) -> Dict[str, Any]:
        """Verify that reported changed files exist and pass basic syntax checks."""
        if not files_changed:
            return {"checked": 0, "passed": True, "issues": []}

        base = Path(self.workdir) if self.workdir else Path.cwd()
        issues: List[str] = []
        checked = 0

        for rel in files_changed:
            p = Path(rel)
            target = p if p.is_absolute() else (base / p)
            checked += 1
            if not target.exists():
                issues.append(f"Reported changed file missing: {rel}")
                continue
            if target.suffix == ".py":
                try:
                    py_compile.compile(str(target), doraise=True)
                except py_compile.PyCompileError as exc:
                    issues.append(f"Syntax error in {rel}: {exc.msg}")

        return {"checked": checked, "passed": len(issues) == 0, "issues": issues}

    def run_command(self, cmd: Optional[List[str]]) -> Dict[str, Any]:
        """Execute a verification command and capture exit code + output."""
        if not cmd:
            return {
                "ran": False,
                "passed": True,
                "returncode": 0,
                "output": "No verification command configured.",
                "duration_sec": 0.0,
            }
        start = time.monotonic()
        try:
            proc = subprocess.run(
                cmd,
                cwd=self.workdir,
                capture_output=True,
                text=True,
                timeout=self.timeout_sec,
            )
            dur = round(time.monotonic() - start, 3)
            combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
            return {
                "ran": True,
                "passed": proc.returncode == 0,
                "returncode": proc.returncode,
                "output": combined.strip()[:8000],
                "duration_sec": dur,
            }
        except subprocess.TimeoutExpired:
            dur = round(time.monotonic() - start, 3)
            return {
                "ran": True,
                "passed": False,
                "returncode": -1,
                "output": f"Verification command timed out after {self.timeout_sec}s.",
                "duration_sec": dur,
            }
        except Exception as exc:
            dur = round(time.monotonic() - start, 3)
            return {
                "ran": True,
                "passed": False,
                "returncode": -1,
                "output": f"Verification error: {exc}",
                "duration_sec": dur,
            }

    def verify_task(
        self,
        *,
        files_changed: Optional[List[str]] = None,
        verify_cmd: Optional[List[str]] = None,
        acceptance_criteria: Optional[List[str]] = None,
        acceptance_fn: Optional[Callable[[Dict[str, Any]], bool]] = None,
        run_regression: bool = False,
    ) -> Dict[str, Any]:
        """Run full post-task verification and return structured evidence."""
        inspection = self.inspect_files(files_changed or [])
        cmd = verify_cmd or self.default_verify_cmd
        cmd_res = self.run_command(cmd)

        reg_res: Optional[Dict[str, Any]] = None
        if run_regression and self.regression_cmd and self.regression_cmd != cmd:
            reg_res = self.run_command(self.regression_cmd)

        passed = inspection["passed"] and cmd_res["passed"]
        if reg_res is not None:
            passed = passed and reg_res["passed"]

        if acceptance_fn is not None:
            try:
                if not acceptance_fn({"inspection": inspection, "command": cmd_res, "regression": reg_res}):
                    passed = False
            except Exception as exc:
                passed = False
                inspection["issues"].append(f"Acceptance check raised: {exc}")

        criteria_status = []
        for ac in acceptance_criteria or []:
            criteria_status.append({
                "criterion": str(ac),
                "status": "PASS" if passed else "FAIL",
            })

        output_parts = []
        if inspection["issues"]:
            output_parts.append("File inspection issues:\n" + "\n".join(inspection["issues"]))
        if cmd_res["ran"]:
            output_parts.append(f"[verify exit={cmd_res['returncode']}]\n{cmd_res['output']}")
        if reg_res is not None and reg_res["ran"]:
            output_parts.append(f"[regression exit={reg_res['returncode']}]\n{reg_res['output']}")

        return {
            "ran": cmd_res["ran"] or (inspection["checked"] > 0),
            "passed": passed,
            "returncode": cmd_res["returncode"] if inspection["passed"] else 1,
            "output": "\n\n".join(output_parts).strip()[:8000] or cmd_res["output"],
            "inspection": inspection,
            "command": cmd_res,
            "regression": reg_res,
            "acceptance_status": criteria_status,
        }
