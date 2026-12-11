"""
core/pm/bug_tracker.py — Structured bug tracking with lifecycle management.

Bug lifecycle:
  OPEN → INVESTIGATING → FIXING → FIXED → VERIFIED
                                        → WONT_FIX
                                        → BLOCKED

Severities: CRITICAL / HIGH / MEDIUM / LOW
"""
from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from core.pm.store import PMStore


SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW")
STATUSES   = ("OPEN", "INVESTIGATING", "FIXING", "FIXED", "VERIFIED", "WONT_FIX", "BLOCKED")


class BugTracker:
    """High-level bug management on top of PMStore."""

    def __init__(self, store: PMStore):
        self.store = store

    def report(
        self,
        title:          str,
        description:    str,
        severity:       str = "MEDIUM",
        *,
        reproduction:   str = "",
        root_cause:     str = "",
        affected_files: Optional[List[str]] = None,
        fix_strategy:   str = "",
        phase:          str = "",
    ) -> dict:
        """Report a new bug. Returns the full bug record."""
        severity = severity.upper()
        if severity not in SEVERITIES:
            severity = "MEDIUM"
        return self.store.add_bug({
            "title":          title,
            "description":    description,
            "severity":       severity,
            "reproduction":   reproduction,
            "root_cause":     root_cause,
            "affected_files": affected_files or [],
            "fix_strategy":   fix_strategy,
            "phase":          phase,
            "status":         "OPEN",
            "fix_attempts":   0,
            "verification":   "",
        })

    def investigate(self, bug_id: str, root_cause: str, fix_strategy: str) -> Optional[dict]:
        return self.store.update_bug(
            bug_id,
            status="INVESTIGATING",
            root_cause=root_cause,
            fix_strategy=fix_strategy,
        )

    def start_fix(self, bug_id: str) -> Optional[dict]:
        b = self.store.update_bug(bug_id, status="FIXING")
        if b:
            bugs = self.store.load_bugs()
            for bug in bugs:
                if bug.get("id") == bug_id:
                    bug["fix_attempts"] = bug.get("fix_attempts", 0) + 1
                    self.store.save_bugs(bugs)
                    return bug
        return b

    def mark_fixed(self, bug_id: str, fix_description: str = "") -> Optional[dict]:
        return self.store.update_bug(
            bug_id,
            status="FIXED",
            fix_description=fix_description,
            fixed_at=datetime.now().isoformat(timespec="seconds"),
        )

    def verify(self, bug_id: str, evidence: str) -> Optional[dict]:
        return self.store.update_bug(
            bug_id,
            status="VERIFIED",
            verification=evidence,
            verified_at=datetime.now().isoformat(timespec="seconds"),
        )

    def wont_fix(self, bug_id: str, reason: str) -> Optional[dict]:
        return self.store.update_bug(bug_id, status="WONT_FIX", wont_fix_reason=reason)

    def block(self, bug_id: str, reason: str) -> Optional[dict]:
        return self.store.update_bug(bug_id, status="BLOCKED", blocker_reason=reason)

    # ── Queries ───────────────────────────────────────────────────────────────

    def open_bugs(self) -> List[dict]:
        return [b for b in self.store.load_bugs() if b.get("status") not in ("FIXED", "VERIFIED", "WONT_FIX")]

    def critical_bugs(self) -> List[dict]:
        return [b for b in self.open_bugs() if b.get("severity") == "CRITICAL"]

    def bugs_for_phase(self, phase_id: str) -> List[dict]:
        return [b for b in self.store.load_bugs() if b.get("phase") == phase_id]

    def summary(self) -> dict:
        all_bugs = self.store.load_bugs()
        open_b   = self.open_bugs()
        return {
            "total":        len(all_bugs),
            "open":         len(open_b),
            "critical":     sum(1 for b in open_b if b.get("severity") == "CRITICAL"),
            "high":         sum(1 for b in open_b if b.get("severity") == "HIGH"),
            "medium":       sum(1 for b in open_b if b.get("severity") == "MEDIUM"),
            "low":          sum(1 for b in open_b if b.get("severity") == "LOW"),
            "fixed":        sum(1 for b in all_bugs if b.get("status") in ("FIXED", "VERIFIED")),
            "verified":     sum(1 for b in all_bugs if b.get("status") == "VERIFIED"),
        }

    def format_bug_list(self) -> str:
        """Return a markdown-formatted bug list for display."""
        all_bugs = self.store.load_bugs()
        if not all_bugs:
            return "No bugs recorded."
        lines = ["| Bug ID | Title | Severity | Status |", "|--------|-------|----------|--------|"]
        for b in all_bugs:
            lines.append(
                f"| {b.get('id','?')} | {b.get('title','?')} "
                f"| {b.get('severity','?')} | {b.get('status','?')} |"
            )
        return "\n".join(lines)
