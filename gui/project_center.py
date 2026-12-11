"""
gui/project_center.py — JARVIS Autonomous Project Control Center overlay.

Beginner-friendly UI integrated into JARVIS's existing HoloPanel/C-palette
design. All state comes from ProjectControlCenterService (no fake progress,
no Qt widgets created off the main thread).
"""
from __future__ import annotations

import json
from typing import Optional

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.pm.control_center import ProjectControlCenterService
from gui.style import btn_css, mono_font, px_font, scroll_css
from gui.theme import C
from gui.widgets import HoloPanel


class ProjectControlCenterOverlay(HoloPanel):
    """User-friendly Autonomous Project Control Center."""

    def __init__(self, parent=None, service: Optional[ProjectControlCenterService] = None):
        super().__init__("PROJECT CONTROL CENTER", "AUTONOMOUS WORK", parent=parent)
        self.service = service or ProjectControlCenterService()
        self.setMinimumSize(780, 560)
        self.resize(840, 610)
        self._current_project_id = ""
        self._build_ui()
        self._refresh_projects()

        self._timer = QTimer(self)
        self._timer.setInterval(1200)
        self._timer.timeout.connect(self.refresh_view)
        self._timer.start()

    def _build_ui(self) -> None:
        lay = self.body
        lay.setSpacing(8)

        # ── Top bar: Project Selector + New Project + Close ───────────────────
        top = QHBoxLayout()
        self._proj_combo = QComboBox()
        self._proj_combo.setMinimumWidth(220)
        self._proj_combo.setFont(px_font(12))
        self._proj_combo.currentIndexChanged.connect(self._on_project_changed)
        top.addWidget(QLabel("Project:"))
        top.addWidget(self._proj_combo, 1)

        self._new_name = QLineEdit()
        self._new_name.setPlaceholderText("New project name...")
        self._new_goal = QLineEdit()
        self._new_goal.setPlaceholderText("What should it build?")
        top.addWidget(self._new_name)
        top.addWidget(self._new_goal, 1)

        btn_create = QPushButton("New Project")
        btn_create.setStyleSheet(btn_css("pri", "center"))
        btn_create.clicked.connect(self._on_create_project)
        top.addWidget(btn_create)

        btn_close = QPushButton("✕")
        btn_close.setFixedWidth(30)
        btn_close.setStyleSheet(btn_css("dim", "center"))
        btn_close.clicked.connect(self.close_overlay)
        top.addWidget(btn_close)
        lay.addLayout(top)

        # ── Workspace & Mode Bar ──────────────────────────────────────────────
        ws_row = QHBoxLayout()
        self._ws_edit = QLineEdit()
        self._ws_edit.setPlaceholderText("Workspace folder (optional for sequential, required for parallel)...")
        ws_row.addWidget(QLabel("Workspace:"))
        ws_row.addWidget(self._ws_edit, 1)

        btn_browse = QPushButton("Browse")
        btn_browse.setStyleSheet(btn_css("dim", "center"))
        btn_browse.clicked.connect(self._browse_workspace)
        ws_row.addWidget(btn_browse)

        self._parallel_chk = QCheckBox("Two-Worker Parallel")
        self._parallel_chk.setChecked(True)
        ws_row.addWidget(self._parallel_chk)

        self._live_chk = QCheckBox("Use AGY CLI")
        self._live_chk.setChecked(False)
        ws_row.addWidget(self._live_chk)
        lay.addLayout(ws_row)

        # ── Controls Bar ──────────────────────────────────────────────────────
        ctrl = QHBoxLayout()
        for label, kind, slot in (
            ("Start Work", "pri", self._on_start),
            ("Pause", "dim", self._on_pause),
            ("Resume", "pri", self._on_resume),
            ("Stop After Task", "dim", self._on_stop_after),
            ("Cancel", "dim", self._on_cancel),
            ("Recover", "dim", self._on_recover),
            ("Final Report", "pri", self._on_audit),
        ):
            b = QPushButton(label)
            b.setStyleSheet(btn_css(kind, "center"))
            b.clicked.connect(slot)
            ctrl.addWidget(b)
        lay.addLayout(ctrl)

        # ── Progress Strip ────────────────────────────────────────────────────
        prog_row = QHBoxLayout()
        self._status_lbl = QLabel("Status: Idle")
        self._status_lbl.setFont(px_font(12, QFont.Weight.DemiBold))
        self._status_lbl.setStyleSheet(f"color: {C.PRI};")
        self._progress_bar = QProgressBar()
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(0)
        prog_row.addWidget(self._status_lbl)
        prog_row.addWidget(self._progress_bar, 1)
        lay.addLayout(prog_row)

        # ── Tabs ──────────────────────────────────────────────────────────────
        self._tabs = QTabWidget()
        self._tabs.setStyleSheet(scroll_css())

        # Tab 1: AI Team (Orchestrator + Worker A + Worker B)
        team_w = QWidget()
        team_lay = QVBoxLayout(team_w)
        self._orch_lbl = QLabel("Master Orchestrator: Idle")
        self._orch_lbl.setFont(px_font(12, QFont.Weight.DemiBold))
        team_lay.addWidget(self._orch_lbl)

        workers_row = QHBoxLayout()
        self._worker_a_box = self._make_readonly_box()
        self._worker_b_box = self._make_readonly_box()
        workers_row.addWidget(self._wrap_box("Worker A", self._worker_a_box))
        workers_row.addWidget(self._wrap_box("Worker B", self._worker_b_box))
        team_lay.addLayout(workers_row, 1)
        self._tabs.addTab(team_w, "AI Team")

        # Tab 2: Task Board
        self._board_box = self._make_readonly_box()
        self._tabs.addTab(self._board_box, "Task Board")

        # Tab 3: Live Activity
        self._activity_box = self._make_readonly_box()
        self._tabs.addTab(self._activity_box, "Live Activity")

        # Tab 4: Changes & Tests
        self._changes_box = self._make_readonly_box()
        self._tabs.addTab(self._changes_box, "Changes && Tests")

        # Tab 5: Problems & Report
        self._problems_box = self._make_readonly_box()
        self._tabs.addTab(self._problems_box, "Problems && Report")

        # Tab 6: Advanced Details
        self._adv_box = self._make_readonly_box()
        self._tabs.addTab(self._adv_box, "Advanced Details")

        # Tab 7: Antigravity Work & Editor
        self._tabs.addTab(self._build_agy_tab(), "Antigravity Work")

        lay.addWidget(self._tabs, 1)

        self._msg_lbl = QLabel("")
        self._msg_lbl.setStyleSheet(f"color: {C.TEXT_DIM};")
        lay.addWidget(self._msg_lbl)

    def _make_readonly_box(self) -> QTextEdit:
        box = QTextEdit()
        box.setReadOnly(True)
        box.setFont(mono_font(10))
        box.setStyleSheet(
            f"background: {C.BG}; color: {C.TEXT}; border: 1px solid {C.BORDER};"
        )
        return box

    def _wrap_box(self, title: str, box: QTextEdit) -> QFrame:
        f = QFrame()
        v = QVBoxLayout(f)
        v.setContentsMargins(0, 0, 0, 0)
        lbl = QLabel(title)
        lbl.setFont(px_font(11, QFont.Weight.DemiBold))
        lbl.setStyleSheet(f"color: {C.ACC};")
        v.addWidget(lbl)
        v.addWidget(box, 1)
        return f

    def close_overlay(self) -> None:
        self._timer.stop()
        self.close()

    def _browse_workspace(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Select Project Workspace")
        if d:
            self._ws_edit.setText(d)
            if self._current_project_id:
                try:
                    self.service.set_workspace(self._current_project_id, d)
                except Exception as exc:
                    self._msg_lbl.setText(str(exc))
            self.refresh_view()

    def _refresh_projects(self, select_id: str = "") -> None:
        projects = self.service.list_projects()
        self._proj_combo.blockSignals(True)
        self._proj_combo.clear()
        for p in projects:
            self._proj_combo.addItem(f"{p['name']} ({p['id']})", p["id"])
        if select_id:
            idx = self._proj_combo.findData(select_id)
            if idx >= 0:
                self._proj_combo.setCurrentIndex(idx)
        self._proj_combo.blockSignals(False)
        self._on_project_changed()

    def _on_project_changed(self) -> None:
        self._current_project_id = self._proj_combo.currentData() or ""
        if self._current_project_id:
            try:
                snap = self.service.get_snapshot(self._current_project_id)
                self._ws_edit.setText(snap.get("workspace", {}).get("path", ""))
            except Exception:
                pass
        self.refresh_view()

    def _on_create_project(self) -> None:
        name = self._new_name.text().strip()
        goal = self._new_goal.text().strip()
        if not name:
            self._msg_lbl.setText("Please enter a project name.")
            return
        res = self.service.create_project(name, goal)
        self._new_name.clear()
        self._new_goal.clear()
        self._msg_lbl.setText(res.get("message", ""))
        self._refresh_projects(select_id=res.get("project_id", ""))

    def _on_start(self) -> None:
        if not self._current_project_id:
            self._msg_lbl.setText("Create or select a project first.")
            return
        msg = self.service.start_work(
            self._current_project_id,
            workdir=self._ws_edit.text().strip() or None,
            parallel=self._parallel_chk.isChecked(),
            use_live_executor=self._live_chk.isChecked(),
        )
        self._msg_lbl.setText(msg)
        self.refresh_view()

    def _on_pause(self) -> None:
        if self._current_project_id:
            self._msg_lbl.setText(self.service.pause(self._current_project_id))
            self.refresh_view()

    def _on_resume(self) -> None:
        if self._current_project_id:
            self._msg_lbl.setText(self.service.resume(self._current_project_id))
            self.refresh_view()

    def _on_stop_after(self) -> None:
        if self._current_project_id:
            self._msg_lbl.setText(self.service.stop_after_current_task(self._current_project_id))
            self.refresh_view()

    def _on_cancel(self) -> None:
        if self._current_project_id:
            self._msg_lbl.setText(self.service.cancel(self._current_project_id))
            self.refresh_view()

    def _on_recover(self) -> None:
        if self._current_project_id:
            self._msg_lbl.setText(self.service.recover(self._current_project_id))
            self.refresh_view()

    def _on_audit(self) -> None:
        if self._current_project_id:
            self._msg_lbl.setText(
                self.service.run_audit(
                    self._current_project_id,
                    workdir=self._ws_edit.text().strip() or None,
                )
            )
            self.refresh_view()

    def refresh_view(self) -> None:
        if not self._current_project_id:
            return
        try:
            snap = self.service.get_snapshot(self._current_project_id)
        except Exception as exc:
            self._msg_lbl.setText(str(exc))
            return

        p = snap["project"]
        ws_info = snap.get("workspace") or {}
        ws_disp = ws_info.get("path") or "Not selected"
        self._status_lbl.setText(
            f"{p['name']} — {snap['orchestrator_state']} ({p['completed_count']}/{p['total_count']} tasks) "
            f"| Workspace: {ws_disp} [{ws_info.get('status', 'Not selected')}]"
        )
        self._progress_bar.setValue(int(p.get("progress_pct", 0)))
        self._orch_lbl.setText(
            f"Master Orchestrator: {snap['orchestrator_state']} | Phase: {p.get('current_phase') or 'None'}"
        )

        for box, wid in ((self._worker_a_box, "worker-a"), (self._worker_b_box, "worker-b")):
            w = snap["workers"][wid]
            box.setPlainText(
                f"Status: {w['status']}\n"
                f"Task: {w['current_task']}\n"
                f"Attempt: {w['attempt']}\n"
                f"Files: {', '.join(w['files']) or 'None'}\n"
                f"Latest Output: {w['latest_result'] or '—'}\n"
                f"Latest Error: {w['latest_error'] or 'None'}"
            )

        board_lines = []
        for t in snap["task_board"]:
            deps = f" | Depends on: {', '.join(t['dependencies'])}" if t["dependencies"] else ""
            board_lines.append(
                f"[{t['status']}] {t['phase_id']} · {t['title']} — Worker: {t['assigned_worker']}{deps}"
            )
        self._board_box.setPlainText("\n".join(board_lines) or "No tasks yet.")

        self._activity_box.setPlainText("\n".join(snap["activity_feed"]) or "No activity yet.")

        ver = snap.get("verification_result") or {}
        changes_text = (
            "Changed Files:\n"
            + ("\n".join(f"  - {f}" for f in snap["changed_files"]) or "  None yet")
            + "\n\nLatest Verification:\n"
            + (ver.get("output") or "Not run yet")
        )
        self._changes_box.setPlainText(changes_text)

        bugs = snap["bugs"]
        bugs_text = "\n".join(
            f"- {b.get('id')} [{b.get('status')}] ({b.get('severity')}): {b.get('title')}"
            for b in bugs
        ) or "No problems recorded."
        rep_text = snap["final_report"] or "Final report not generated yet."
        self._problems_box.setPlainText(f"Problems:\n{bugs_text}\n\n{'='*40}\nFinal Report:\n{rep_text}")

        self._adv_box.setPlainText(json.dumps(snap["advanced_details"], indent=2))
        self._refresh_agy_jobs()

    # ── Antigravity Work & Editor Tab ─────────────────────────────────────────

    def _build_agy_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(6)

        row1 = QHBoxLayout()
        self._agy_jobs_combo = QComboBox()
        self._agy_jobs_combo.setFont(px_font(11))
        self._agy_jobs_combo.currentIndexChanged.connect(self._on_agy_job_selected)
        row1.addWidget(QLabel("Saved Jobs:"))
        row1.addWidget(self._agy_jobs_combo, 1)
        btn_ref = QPushButton("Refresh")
        btn_ref.setStyleSheet(btn_css("dim", "center"))
        btn_ref.clicked.connect(lambda: self._refresh_agy_jobs(force=True))
        row1.addWidget(btn_ref)
        v.addLayout(row1)

        row2 = QHBoxLayout()
        self._agy_mode = QComboBox()
        self._agy_mode.addItem("Add Feature to Project", "add_feature")
        self._agy_mode.addItem("Build New Project", "build_project")
        self._agy_ws = QLineEdit()
        self._agy_ws.setPlaceholderText("Project workspace path (optional; auto-detected if blank)...")
        btn_b = QPushButton("Browse")
        btn_b.setStyleSheet(btn_css("dim", "center"))
        btn_b.clicked.connect(self._browse_agy_ws)
        self._agy_push = QCheckBox("Push to GitHub")
        row2.addWidget(self._agy_mode)
        row2.addWidget(self._agy_ws, 1)
        row2.addWidget(btn_b)
        row2.addWidget(self._agy_push)
        v.addLayout(row2)

        self._agy_instr = QTextEdit()
        self._agy_instr.setPlaceholderText("Describe the feature or project work for Antigravity...")
        self._agy_instr.setMaximumHeight(95)
        self._agy_instr.setFont(px_font(12))
        self._agy_instr.setStyleSheet(f"background: {C.BG}; color: {C.TEXT}; border: 1px solid {C.BORDER};")
        v.addWidget(self._agy_instr)

        btns = QHBoxLayout()
        b_new = QPushButton("Run New Work")
        b_new.setStyleSheet(btn_css("pri", "center"))
        b_new.clicked.connect(self._on_agy_run_new)
        b_save = QPushButton("Save Edit")
        b_save.setStyleSheet(btn_css("dim", "center"))
        b_save.clicked.connect(lambda: self._on_agy_edit(rerun=False))
        b_rerun = QPushButton("Save & Re-run")
        b_rerun.setStyleSheet(btn_css("pri", "center"))
        b_rerun.clicked.connect(lambda: self._on_agy_edit(rerun=True))
        btns.addWidget(b_new)
        btns.addWidget(b_save)
        btns.addWidget(b_rerun)
        v.addLayout(btns)

        self._agy_output = self._make_readonly_box()
        v.addWidget(self._agy_output, 1)
        self._agy_last_sig = ""
        return w

    def _browse_agy_ws(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Select Antigravity Project Folder")
        if d:
            self._agy_ws.setText(d)

    def _refresh_agy_jobs(self, force: bool = False) -> None:
        try:
            from plugins.agy_autopilot import list_jobs
            jobs = list_jobs(25)
        except Exception:
            jobs = []
        sig = "|".join(f"{j.get('job_id')}:{j.get('status')}:{j.get('updated_at', '')}" for j in jobs)
        if not force and sig == getattr(self, "_agy_last_sig", ""):
            return
        self._agy_last_sig = sig
        cur_id = self._agy_jobs_combo.currentData()
        self._agy_jobs_combo.blockSignals(True)
        self._agy_jobs_combo.clear()
        self._agy_jobs_combo.addItem("+ New Antigravity Work", "")
        for j in jobs:
            label = f"[{j.get('status', '?').upper()}] {j.get('job_id')} · {j.get('instruction', '')[:42]}"
            self._agy_jobs_combo.addItem(label, j.get("job_id"))
        if cur_id:
            idx = self._agy_jobs_combo.findData(cur_id)
            if idx >= 0:
                self._agy_jobs_combo.setCurrentIndex(idx)
        self._agy_jobs_combo.blockSignals(False)
        self._on_agy_job_selected()

    def _on_agy_job_selected(self) -> None:
        jid = self._agy_jobs_combo.currentData()
        if not jid:
            return
        try:
            from plugins.agy_autopilot import get_job
            j = get_job(jid)
            if not j:
                return
            self._agy_ws.setText(j.get("workspace", ""))
            self._agy_instr.setPlainText(j.get("instruction", ""))
            self._agy_push.setChecked(bool(j.get("push_to_github", False)))
            idx = self._agy_mode.findData(j.get("action", "add_feature"))
            if idx >= 0:
                self._agy_mode.setCurrentIndex(idx)
            self._agy_output.setPlainText(
                j.get("summary")
                or j.get("error")
                or f"Job {jid} [{j.get('status')}] in {j.get('workspace')}"
            )
        except Exception as exc:
            self._msg_lbl.setText(str(exc))

    def _on_agy_run_new(self) -> None:
        instr = self._agy_instr.toPlainText().strip()
        if not instr:
            self._msg_lbl.setText("Enter an instruction for Antigravity.")
            return
        try:
            from plugins.agy_autopilot import start_autopilot_job
            job = start_autopilot_job(
                action=self._agy_mode.currentData(),
                instruction=instr,
                project_path=self._agy_ws.text().strip(),
                push_to_github=self._agy_push.isChecked(),
                confirm=True,
            )
            self._msg_lbl.setText(f"Started {job['job_id']} in {job['workspace']}")
            self._refresh_agy_jobs(force=True)
            idx = self._agy_jobs_combo.findData(job["job_id"])
            if idx >= 0:
                self._agy_jobs_combo.setCurrentIndex(idx)
        except Exception as exc:
            self._msg_lbl.setText(f"Failed: {exc}")

    def _on_agy_edit(self, rerun: bool = False) -> None:
        jid = self._agy_jobs_combo.currentData()
        if not jid:
            self._on_agy_run_new() if rerun else self._msg_lbl.setText("Select a saved job to edit.")
            return
        try:
            from plugins.agy_autopilot import update_job
            res = update_job(
                jid,
                instruction=self._agy_instr.toPlainText().strip(),
                project_path=self._agy_ws.text().strip(),
                push_to_github=self._agy_push.isChecked(),
                rerun=rerun,
            )
            self._msg_lbl.setText(
                f"Re-running as {res['job_id']}" if rerun else f"Saved edits to {jid}."
            )
            self._refresh_agy_jobs(force=True)
        except Exception as exc:
            self._msg_lbl.setText(f"Edit failed: {exc}")
