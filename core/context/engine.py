"""
core/context/engine.py — Desktop Context Awareness & Session Continuity Engine.

Reuses DesktopPerceptionEngine, ScreenIntelligenceEngine, PMStore,
CheckpointManager, and ProjectControlCenterService without duplicating them.
No continuous screenshot recording; captures on demand only.
"""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.context.models import (
    EvidenceRecord,
    SessionContext,
    _now_iso,
)
from core.pm.checkpoint_manager import CheckpointManager
from core.pm.store import PMStore

_SECRET_RE = re.compile(
    r"(api[_-]?key|password|passwd|secret|bearer\s+[a-z0-9\-\._]+|sk-[a-z0-9]{12,}|aiza[0-9a-z\-_]{20,})",
    re.I,
)


def _sanitize_text(text: str, limit: int = 300) -> str:
    s = " ".join(str(text or "").split())
    if _SECRET_RE.search(s):
        return "[REDACTED_SENSITIVE_TEXT]"
    return s[:limit]


def _read_git_branch(ws: Path) -> str:
    head = ws / ".git" / "HEAD"
    if not head.is_file():
        return ""
    try:
        raw = head.read_text(encoding="utf-8", errors="replace").strip()
        if raw.startswith("ref: refs/heads/"):
            return raw.replace("ref: refs/heads/", "", 1)
        return raw[:12]
    except Exception:
        return ""


class DesktopContextEngine:
    """Thread-safe, on-demand desktop & session continuity engine."""

    def __init__(
        self,
        *,
        window_ttl_sec: float = 5.0,
        screen_ttl_sec: float = 10.0,
        task_ttl_sec: float = 2.0,
        perception_fn: Optional[Callable[[bool], Any]] = None,
        screen_intel_fn: Optional[Callable[[Any, str], Any]] = None,
    ):
        self.window_ttl_sec = float(window_ttl_sec)
        self.screen_ttl_sec = float(screen_ttl_sec)
        self.task_ttl_sec = float(task_ttl_sec)
        self._perception_fn = perception_fn
        self._screen_intel_fn = screen_intel_fn
        self._lock = threading.RLock()
        self.ctx = SessionContext()

    def reset_context(self) -> SessionContext:
        with self._lock:
            self.ctx.reset()
            return self.ctx

    def record_conversation_turn(
        self,
        user_text: str = "",
        assistant_text: str = "",
        *,
        decision: str = "",
        constraint: str = "",
    ) -> None:
        with self._lock:
            if user_text:
                clean_u = _sanitize_text(user_text)
                self.ctx.conversation.recent_instructions.append(clean_u)
                self.ctx.conversation.recent_instructions = self.ctx.conversation.recent_instructions[-10:]
                self.ctx.evidence["conversation_user"] = EvidenceRecord(
                    key="conversation_user",
                    source="conversation",
                    value=clean_u,
                    confidence="HIGH",
                    observed=True,
                    ttl_sec=0.0,
                )
            if assistant_text:
                clean_a = _sanitize_text(assistant_text)
                self.ctx.conversation.recent_responses.append(clean_a)
                self.ctx.conversation.recent_responses = self.ctx.conversation.recent_responses[-10:]
            if decision:
                self.ctx.conversation.decisions.append(_sanitize_text(decision))
                self.ctx.conversation.decisions = self.ctx.conversation.decisions[-10:]
            if constraint:
                self.ctx.conversation.constraints.append(_sanitize_text(constraint))
                self.ctx.conversation.constraints = self.ctx.conversation.constraints[-10:]
            self.ctx.last_updated = _now_iso()

    def refresh_desktop(self, *, capture_screen: bool = False, question: str = "") -> SessionContext:
        """Refresh desktop context on demand (no continuous recording)."""
        with self._lock:
            obs = None
            if self._perception_fn is not None:
                obs = self._perception_fn(capture_screen)
            else:
                from core.perception import DesktopPerceptionEngine
                obs = DesktopPerceptionEngine().observe(
                    capture_screen=capture_screen,
                    include_rois=capture_screen,
                )

            if obs is None:
                return self.ctx

            win = getattr(obs, "active_window", None)
            if win is not None:
                title = str(getattr(win, "title", "") or "")
                proc = str(getattr(win, "process_name", "") or "")
                self.ctx.desktop.window_title = title
                self.ctx.desktop.process_name = proc
                self.ctx.desktop.active_app = proc or title
                self.ctx.desktop.updated_at = _now_iso()
                self.ctx.desktop.mono_ts = time.monotonic()

                if title or proc:
                    self.ctx.evidence["active_window"] = EvidenceRecord(
                        key="active_window",
                        source="desktop_perception",
                        value=f"{title} ({proc})".strip(),
                        confidence="HIGH",
                        observed=True,
                        ttl_sec=self.window_ttl_sec,
                    )

            # Optional Screen Intelligence analysis when screen capture was requested
            if capture_screen and getattr(obs, "screenshot_bytes", None):
                intel = None
                if self._screen_intel_fn is not None:
                    intel = self._screen_intel_fn(obs, question or "What is on my screen?")
                else:
                    from core.screen_intelligence import PerceptionSnapshot, ScreenIntelligenceEngine
                    cur = getattr(obs, "cursor", None)
                    snap = PerceptionSnapshot(
                        active_window_title=self.ctx.desktop.window_title,
                        active_process=self.ctx.desktop.process_name,
                        cursor_x=getattr(cur, "x", None),
                        cursor_y=getattr(cur, "y", None),
                        screenshot_bytes=obs.screenshot_bytes,
                        screen_width=getattr(obs, "screen_width", 0),
                        screen_height=getattr(obs, "screen_height", 0),
                        dpi_scale=getattr(obs, "dpi_scale", 1.0),
                    )
                    intel = ScreenIntelligenceEngine().analyze(snap, question or "What is on my screen?")

                if intel is not None:
                    ct = getattr(intel, "cursor_target", None)
                    if ct and getattr(ct, "best_target", None):
                        self.ctx.desktop.cursor_target = ct.best_target.label
                        self.ctx.evidence["cursor_target"] = EvidenceRecord(
                            key="cursor_target",
                            source="screen_intelligence",
                            value=ct.best_target.label,
                            confidence=getattr(ct, "confidence", "MEDIUM"),
                            observed=True,
                            ttl_sec=self.screen_ttl_sec,
                        )
                    lines = list(getattr(intel, "ocr_lines", []) or [])
                    if lines:
                        self.ctx.desktop.visible_elements = lines[:10]

                # Detect if active window changed while slow OCR/vision was running
                if self._perception_fn is not None and (self.ctx.desktop.window_title or self.ctx.desktop.process_name):
                    try:
                        obs_after = self._perception_fn(False)
                        win_after = getattr(obs_after, "active_window", None)
                        if win_after is not None:
                            t_after = str(getattr(win_after, "title", "") or "")
                            p_after = str(getattr(win_after, "process_name", "") or "")
                            if (t_after and t_after != self.ctx.desktop.window_title) or (
                                p_after and p_after != self.ctx.desktop.process_name
                            ):
                                self.ctx.conflicts.append(
                                    f"Active window changed during analysis (was '{self.ctx.desktop.window_title}', now '{t_after}')."
                                )
                                self.ctx.desktop.window_title = t_after
                                self.ctx.desktop.process_name = p_after
                                self.ctx.desktop.active_app = p_after or t_after
                    except Exception:
                        pass

            self._recompute_confidence()
            self.ctx.last_updated = _now_iso()
            return self.ctx

    def refresh_project_and_tasks(self, *, project_hint: str = "") -> SessionContext:
        """Link and verify project & task state from PMStore, CheckpointManager, and filesystem."""
        with self._lock:
            self.ctx.conflicts.clear()
            projects = PMStore.list_projects()
            chosen_store: Optional[PMStore] = None

            if project_hint:
                chosen_store = PMStore.find_project(project_hint)
            if chosen_store is None and self.ctx.project.pm_project_id:
                chosen_store = PMStore.find_project(self.ctx.project.pm_project_id)
            if chosen_store is None and projects:
                # Match against active window title if possible
                win_low = (self.ctx.desktop.window_title or "").lower()
                for p in projects:
                    if p.get("name", "").lower() in win_low:
                        chosen_store = PMStore(p["id"])
                        break
                if chosen_store is None and len(projects) == 1:
                    chosen_store = PMStore(projects[0]["id"])

            if chosen_store is None:
                self.ctx.project.link_status = "UNLINKED"
                self._recompute_confidence()
                return self.ctx

            proj_data = chosen_store.load_project()
            cp = CheckpointManager(chosen_store).load()
            tasks = chosen_store.load_tasks()

            proj_name = str(proj_data.get("name") or chosen_store.project_id)
            ws_raw = str(proj_data.get("workspace") or cp.get("workspace") or "").strip()
            ws_verified = False
            ws_resolved = ""
            branch = ""
            rel_files: List[str] = []
            test_files: List[str] = []

            if ws_raw:
                ws_p = Path(ws_raw)
                if ws_p.exists() and ws_p.is_dir():
                    ws_verified = True
                    ws_resolved = str(ws_p.resolve())
                    branch = _read_git_branch(ws_p)
                    for f in sorted(ws_p.rglob("*.py"))[:30]:
                        rel = str(f.relative_to(ws_p)).replace("\\", "/")
                        if "test" in rel.lower():
                            test_files.append(rel)
                        else:
                            rel_files.append(rel)

            # Determine link status conservatively
            win_low = (self.ctx.desktop.window_title or "").lower()
            if proj_name.lower() in win_low and ws_verified:
                link_status = "ACTIVE"
            elif ws_verified:
                link_status = "OPENED"
            elif proj_name.lower() in win_low:
                link_status = "VISIBLE"
            else:
                link_status = "SELECTED"

            # Detect conflict between visible desktop cursor/window and linked PM project
            cursor_t = (self.ctx.desktop.cursor_target or "").strip()
            if (
                cursor_t
                and cursor_t.lower() != proj_name.lower()
                and win_low
                and proj_name.lower() in win_low
                and any(p.get("name", "").lower() == cursor_t.lower() for p in projects)
            ):
                self.ctx.conflicts.append(
                    f"Sidebar/cursor shows '{cursor_t}', while active workspace is '{proj_name}'."
                )

            self.ctx.project.pm_project_id = chosen_store.project_id
            self.ctx.project.project_name = proj_name
            self.ctx.project.workspace_path = ws_resolved or ws_raw
            self.ctx.project.workspace_verified = ws_verified
            self.ctx.project.git_branch = branch
            self.ctx.project.relevant_files = rel_files[:15]
            self.ctx.project.tests = test_files[:15]
            self.ctx.project.link_status = link_status

            # Task continuity reconstruction from checkpoint & tasks.json
            completed = [t.get("name", t.get("id")) for t in tasks if t.get("status") == "COMPLETED"]
            running = [t.get("name", t.get("id")) for t in tasks if t.get("status") == "IN_PROGRESS"]
            failed = [t.get("name", t.get("id")) for t in tasks if t.get("status") == "FAILED"]
            blocked = [t.get("name", t.get("id")) for t in tasks if t.get("status") == "BLOCKED"]

            self.ctx.task.goal = str(proj_data.get("goal") or "")
            self.ctx.task.current_task = str(cp.get("current_task") or (running[0] if running else ""))
            self.ctx.task.last_task = str(cp.get("last_successful_task") or (completed[-1] if completed else ""))
            self.ctx.task.task_status = str(cp.get("status") or "IDLE")
            self.ctx.task.completed_work = completed
            self.ctx.task.running_work = running
            self.ctx.task.failed_work = failed
            self.ctx.task.blocked_work = blocked
            self.ctx.task.checkpoint_status = str(cp.get("status") or "IDLE")

            if blocked or failed:
                self.ctx.task.next_step = f"Resolve blocker/failure on '{self.ctx.task.current_task or 'current task'}'."
            elif self.ctx.task.task_status in ("PAUSED", "IDLE"):
                self.ctx.task.next_step = f"Resume '{proj_name}' from checkpoint."
            elif self.ctx.task.task_status == "COMPLETED":
                self.ctx.task.next_step = "All tasks completed; review final report."
            else:
                self.ctx.task.next_step = "Continue current task execution."

            self.ctx.evidence["project_link"] = EvidenceRecord(
                key="project_link",
                source="pm_store+filesystem" if ws_verified else "pm_store",
                value=f"{proj_name} [{link_status}]",
                confidence="HIGH" if ws_verified else "MEDIUM",
                observed=ws_verified,
                ttl_sec=self.task_ttl_sec,
            )
            self._recompute_confidence()
            self.ctx.last_updated = _now_iso()
            return self.ctx

    def _recompute_confidence(self) -> None:
        # Confidence: never inflate from weak/inferred sources alone
        strong_observed = [
            ev for ev in self.ctx.evidence.values()
            if ev.is_fresh() and ev.observed and ev.confidence in ("HIGH", "MEDIUM")
        ]
        distinct_sources = {ev.source for ev in strong_observed}
        has_stale_desktop = any(
            k in ("active_window", "cursor_target") and not ev.is_fresh()
            for k, ev in self.ctx.evidence.items()
        )
        if not strong_observed or has_stale_desktop:
            if any(not ev.is_fresh() for ev in self.ctx.evidence.values()):
                self.ctx.overall_confidence = "LOW"
            else:
                self.ctx.overall_confidence = "UNKNOWN" if not self.ctx.evidence else "LOW"
        elif self.ctx.conflicts:
            self.ctx.overall_confidence = "MEDIUM"
        elif len(distinct_sources) >= 2 and any(ev.confidence == "HIGH" for ev in strong_observed):
            self.ctx.overall_confidence = "HIGH"
        elif any(ev.confidence == "HIGH" for ev in strong_observed):
            self.ctx.overall_confidence = "MEDIUM"
        else:
            self.ctx.overall_confidence = "LOW"

    def answer_query(self, question: str, *, project_hint: str = "") -> Dict[str, Any]:
        """Route a user question with question-specific evidence ranking and minimal capture."""
        t0 = time.monotonic()
        q = (question or "").strip().lower()
        need_cursor = any(k in q for k in ("mouse", "cursor", "pointing", "under my"))
        need_error = any(k in q for k in ("error", "fail", "exception", "traceback", "crash"))
        need_screen = any(k in q for k in ("explain this screen", "read my screen", "written on", "what is on"))
        need_app = any(k in q for k in ("which application", "what application", "what app"))
        need_project = any(k in q for k in ("project", "workspace", "chat-bot"))
        need_continue = any(k in q for k in (
            "continue", "resume", "where we stopped", "what was i doing",
            "what should i do next", "completed", "is this project running", "task",
        ))

        captured_screen = False
        skipped_capture = False

        # 1. Application-only route: Foreground window API > Accessibility > Vision (no screenshot)
        if need_app and not (need_cursor or need_screen or need_project or need_error):
            self.refresh_desktop(capture_screen=False)
            skipped_capture = True
            app = self.ctx.desktop.active_app or self.ctx.desktop.window_title
            win = self.ctx.desktop.window_title
            if app:
                conf = "HIGH" if (self.ctx.desktop.process_name and win) else "MEDIUM"
                ans = f"Direct observation ({conf} CONFIDENCE): Active application is {app}" + (
                    f" (window: '{win}')." if win and win != app else "."
                )
            else:
                conf = "UNKNOWN"
                ans = "UNKNOWN: I cannot verify the active application right now."
            return {
                "route": "application",
                "answer": ans,
                "confidence": conf,
                "captured_screen": False,
                "skipped_capture": True,
                "timing_ms": round((time.monotonic() - t0) * 1000, 2),
                "context": self.ctx.to_dict(),
            }

        # 2. Capture screen ONLY when cursor, screen reading, or error extraction needs it
        if need_cursor or need_screen or need_error:
            self.refresh_desktop(capture_screen=True, question=question)
            captured_screen = True
        else:
            self.refresh_desktop(capture_screen=False)
            skipped_capture = True

        if need_project or need_continue or not need_app:
            self.refresh_project_and_tasks(project_hint=project_hint)

        # 3. Conflict detection (do not silently merge disagreeing sources)
        if self.ctx.conflicts:
            app_part = (
                f"{self.ctx.desktop.active_app} is the active application. "
                if self.ctx.desktop.active_app else ""
            )
            return {
                "route": "clarification",
                "answer": f"{app_part}{self.ctx.conflicts[0]} Which project should I continue?",
                "confidence": "MEDIUM",
                "captured_screen": captured_screen,
                "skipped_capture": skipped_capture,
                "timing_ms": round((time.monotonic() - t0) * 1000, 2),
                "context": self.ctx.to_dict(),
            }

        # 4. Cursor target route
        if need_cursor:
            target = self.ctx.desktop.cursor_target
            if target:
                ev = self.ctx.evidence.get("cursor_target")
                conf = ev.confidence if ev else "MEDIUM"
                ans = f"Direct observation ({conf} CONFIDENCE): Your cursor is pointing at '{target}'."
            else:
                conf = "UNKNOWN"
                ans = "UNKNOWN: Cursor target could not be verified from the current observation."
            return {
                "route": "cursor",
                "answer": ans,
                "confidence": conf,
                "captured_screen": captured_screen,
                "skipped_capture": skipped_capture,
                "timing_ms": round((time.monotonic() - t0) * 1000, 2),
                "context": self.ctx.to_dict(),
            }

        # 5. Task continuity route (ExecutionTracker > CheckpointManager > Conversation)
        if need_continue:
            if not self.ctx.project.pm_project_id:
                return {
                    "route": "continuity",
                    "answer": "UNKNOWN: No active managed project is linked yet. Tell me which project or folder to continue.",
                    "confidence": "UNKNOWN",
                    "captured_screen": captured_screen,
                    "skipped_capture": skipped_capture,
                    "timing_ms": round((time.monotonic() - t0) * 1000, 2),
                    "context": self.ctx.to_dict(),
                }
            if self.ctx.task.running_work:
                return {
                    "route": "continuity",
                    "answer": (
                        f"Project '{self.ctx.project.project_name}' is already running "
                        f"({', '.join(self.ctx.task.running_work)}). I will not start a duplicate run."
                    ),
                    "confidence": "HIGH",
                    "captured_screen": captured_screen,
                    "skipped_capture": skipped_capture,
                    "timing_ms": round((time.monotonic() - t0) * 1000, 2),
                    "context": self.ctx.to_dict(),
                }
            return {
                "route": "continuity",
                "answer": (
                    f"Project '{self.ctx.project.project_name}' ({self.ctx.task.task_status}, "
                    f"link: {self.ctx.project.link_status}): "
                    f"{len(self.ctx.task.completed_work)} completed. Next step: {self.ctx.task.next_step}"
                ),
                "confidence": self.ctx.overall_confidence,
                "captured_screen": captured_screen,
                "skipped_capture": skipped_capture,
                "timing_ms": round((time.monotonic() - t0) * 1000, 2),
                "context": self.ctx.to_dict(),
            }

        # 6. Grounded summary / screen reading / project identity
        summary = self.ctx.format_status_summary()
        if self.ctx.desktop.visible_elements:
            summary += "\nVISIBLE TEXT (OCR): " + " | ".join(self.ctx.desktop.visible_elements[:5])
        return {
            "route": "screen" if (need_screen or need_error) else "summary",
            "answer": summary,
            "confidence": self.ctx.overall_confidence,
            "captured_screen": captured_screen,
            "skipped_capture": skipped_capture,
            "timing_ms": round((time.monotonic() - t0) * 1000, 2),
            "context": self.ctx.to_dict(),
        }
