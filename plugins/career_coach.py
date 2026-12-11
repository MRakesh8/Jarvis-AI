"""
plugins/career_coach.py — Job Readiness, LinkedIn Growth & Portfolio Coach.

Helps the user get job-ready:
  - Generates LinkedIn posts for projects & milestones
  - Audits & rewrites LinkedIn profiles (headline, about, projects, skills)
  - Turns GitHub projects into ATS-friendly resume bullet points
  - Builds end-to-end job readiness roadmaps
  - Runs interactive mock interview quizzes via JarvisUI.show_quiz()
  - Tracks job applications in memory/job_applications.json
"""
from __future__ import annotations

import json
import secrets
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from core import gemini

PLUGIN = {
    "name": "career_coach",
    "description": (
        "Personal career coach, LinkedIn strategist, and job-prep assistant. Use to generate "
        "LinkedIn posts for projects, audit/improve a LinkedIn profile, write ATS resume bullets, "
        "create a job-readiness roadmap, run a mock interview quiz, or track job applications."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": [
                    "linkedin_post",
                    "profile_audit",
                    "resume_bullets",
                    "job_roadmap",
                    "interview_prep",
                    "track_application",
                    "list_applications",
                ],
                "description": "Career & LinkedIn action to perform.",
            },
            "project_or_topic": {
                "type": "STRING",
                "description": "Project name/description, target job role, or LinkedIn profile text.",
            },
            "target_role": {
                "type": "STRING",
                "description": "Target job role (e.g. 'Full-Stack Developer', 'AI Engineer').",
            },
            "company": {
                "type": "STRING",
                "description": "Company name for track_application.",
            },
            "status": {
                "type": "STRING",
                "description": "Application status (e.g. applied, interview, offer, rejected).",
            },
        },
        "required": ["action"],
    },
}

_LOCK = threading.Lock()


def _base_dir() -> Path:
    return Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent


def _apps_path() -> Path:
    p = _base_dir() / "memory" / "job_applications.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _load_apps() -> list[dict[str, Any]]:
    p = _apps_path()
    with _LOCK:
        if not p.exists():
            return []
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []


def _save_apps(apps: list[dict[str, Any]]) -> None:
    p = _apps_path()
    with _LOCK:
        p.write_text(json.dumps(apps, indent=2, ensure_ascii=False), encoding="utf-8")


def _show(player, title: str, text: str) -> None:
    if player is not None:
        try:
            player.show_content(title, text)
        except Exception:
            pass


def _log(player, text: str) -> None:
    if player is not None:
        try:
            player.write_log(f"JARVIS [Career]: {text}")
        except Exception:
            pass


def _save_post_draft(topic: str, content: str) -> Path | None:
    try:
        out_dir = _base_dir() / "reports" / "linkedin_posts"
        out_dir.mkdir(parents=True, exist_ok=True)
        slug = "".join(c if c.isalnum() else "-" for c in topic.lower())[:32].strip("-") or "post"
        path = out_dir / f"{datetime.now().strftime('%Y-%m-%d')}-{slug}.md"
        path.write_text(content, encoding="utf-8")
        return path
    except Exception:
        return None


def _run_linkedin_post(topic: str, target_role: str, player) -> None:
    prompt = (
        f"Write 3 high-performing LinkedIn post options about this project/milestone: '{topic}'.\n"
        f"Target audience: recruiters & hiring managers for {target_role or 'Software / AI Engineering'} roles.\n"
        "Provide:\n"
        "Option 1: Builder Story (hook + problem + what I built + lesson learned + CTA + 5 hashtags)\n"
        "Option 2: Technical Deep-Dive (architecture, challenges solved, metrics)\n"
        "Option 3: Short & Punchy (under 100 words, ideal with a demo screenshot/video)\n"
    )
    posts = gemini.text(prompt, tier=gemini.SMART, timeout_ms=45_000)
    if not posts:
        posts = (
            f"LinkedIn Post Draft — {topic}\n\n"
            f"Just shipped {topic}!\n"
            "What I built, why it matters, and what I learned along the way.\n"
            "#SoftwareEngineering #BuildInPublic #Projects"
        )
    saved = _save_post_draft(topic, posts)
    if saved:
        posts += f"\n\n[Saved draft to {saved}]"
    _show(player, "LINKEDIN POST DRAFTS", posts)
    _log(player, "Generated 3 LinkedIn post drafts on screen.")


def _run_profile_audit(profile_text: str, target_role: str, player) -> None:
    prompt = (
        f"You are an expert tech recruiter & LinkedIn strategist for {target_role or 'Software/AI'} roles.\n"
        f"Profile / background provided:\n{profile_text[:4000]}\n\n"
        "Provide:\n"
        "1. 3 High-Impact LinkedIn Headlines (keyword-rich for recruiters)\n"
        "2. Rewritten 'About' Summary (clear, metric-driven, authentic)\n"
        "3. Featured Section & GitHub/Live-Demo Checklist\n"
        "4. Top 10 ATS/Recruiter Keywords to add to Skills\n"
    )
    audit = gemini.text(prompt, tier=gemini.SMART, timeout_ms=45_000) or "Add a role-focused headline, quantified project bullets, and pinned GitHub/live demo links in Featured."
    _show(player, "LINKEDIN PROFILE UPGRADE", audit)
    _log(player, "LinkedIn profile audit ready on screen.")


def _run_resume_bullets(project: str, target_role: str, player) -> None:
    prompt = (
        f"Convert this project/experience into 5 strong, ATS-friendly resume bullet points for a "
        f"{target_role or 'Software Engineer'} role using Action Verb + Tech Stack + Impact:\n\n{project}"
    )
    bullets = gemini.text(prompt, tier=gemini.SMART, timeout_ms=35_000) or f"- Built {project} with modular architecture and automated testing."
    _show(player, "ATS RESUME BULLETS", bullets)
    _log(player, "Resume bullets ready on screen.")


def _run_job_roadmap(target_role: str, background: str, player) -> None:
    prompt = (
        f"Create a complete, actionable Job-Getting Roadmap for '{target_role or 'Software / AI Developer'}'.\n"
        f"Current context: {background or 'Building projects on GitHub, Vercel/Render, and LinkedIn'}.\n"
        "Include:\n"
        "1. Portfolio Requirements (must-have GitHub + live deployed projects)\n"
        "2. LinkedIn & Networking Weekly Routine (posts, recruiter outreach)\n"
        "3. Technical Interview Prep Plan (coding, system design, project deep-dives)\n"
        "4. Daily Application Strategy (quality over spam)\n"
    )
    plan = gemini.text(prompt, tier=gemini.SMART, timeout_ms=45_000) or "1. Polish 2-3 deployed GitHub projects.\n2. Optimize LinkedIn & resume.\n3. Apply daily + share build-in-public posts."
    _show(player, f"JOB ROADMAP: {(target_role or 'TECH').upper()}", plan)
    _log(player, "Job readiness roadmap ready on screen.")


def _run_interview_quiz(target_role: str, player) -> None:
    prompt = (
        f"Generate 4 realistic technical & project-based interview questions for a {target_role or 'Software Engineer'} role.\n"
        "Return JSON ONLY as a list of objects: "
        '[{"question": str, "options": [4 short options or []], "answer": str, "note": str}]'
    )
    raw = gemini.as_json(prompt, tier=gemini.SMART, timeout_ms=45_000)
    questions = []
    if isinstance(raw, list):
        for q in raw[:4]:
            if isinstance(q, dict) and q.get("question") and q.get("answer"):
                opts = q.get("options") if isinstance(q.get("options"), list) else []
                questions.append({
                    "question": str(q["question"]),
                    "options": [str(o) for o in opts],
                    "answer": str(q["answer"]),
                    "note": str(q.get("note") or ""),
                })
    if not questions:
        questions = [{
            "question": f"How would you explain your flagship project's architecture and hardest bug in a {target_role or 'tech'} interview?",
            "options": [],
            "answer": "Problem, architecture, bottleneck, fix, and measurable result",
            "note": "Structure project answers using Problem -> Architecture -> Trade-off -> Outcome.",
        }]
    if player is not None:
        try:
            player.show_quiz(f"Mock Interview: {target_role or 'Software Engineer'}", questions)
        except Exception:
            _show(player, "MOCK INTERVIEW", json.dumps(questions, indent=2))
    _log(player, "Mock interview quiz displayed on screen.")


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        p = dict(parameters or {})
        action = str(p.get("action") or "job_roadmap").strip().lower()
        topic = str(p.get("project_or_topic") or "").strip()
        role = str(p.get("target_role") or "Software & AI Developer").strip()

        if action == "track_application":
            company = str(p.get("company") or "").strip()
            if not company:
                return "Specify the company name to log the job application."
            apps = _load_apps()
            apps.append({
                "id": "j" + secrets.token_hex(2),
                "company": company,
                "role": role,
                "status": str(p.get("status") or "applied").strip(),
                "date": datetime.now().strftime("%Y-%m-%d"),
                "notes": topic,
            })
            _save_apps(apps)
            return f"Logged application to {company} for {role}."

        if action == "list_applications":
            apps = _load_apps()
            if not apps:
                return "No job applications tracked yet."
            lines = [f"- [{a['status'].upper()}] {a['company']} — {a['role']} ({a['date']})" for a in apps[-20:]]
            _show(player, "JOB APPLICATIONS", "\n".join(lines))
            return f"You have {len(apps)} tracked job application(s). Displayed on screen."

        if action == "linkedin_post":
            if not topic:
                return "Tell me which project or achievement you want to post about on LinkedIn."
            threading.Thread(target=_run_linkedin_post, args=(topic, role, player), daemon=True).start()
            return f"Writing 3 LinkedIn post drafts for '{topic}'; they will appear on screen shortly."

        if action == "profile_audit":
            threading.Thread(target=_run_profile_audit, args=(topic or role, role, player), daemon=True).start()
            return "Auditing your LinkedIn profile and generating headline/summary upgrades."

        if action == "resume_bullets":
            if not topic:
                return "Tell me which project or experience to turn into resume bullets."
            threading.Thread(target=_run_resume_bullets, args=(topic, role, player), daemon=True).start()
            return "Generating ATS-optimized resume bullet points now."

        if action == "job_roadmap":
            threading.Thread(target=_run_job_roadmap, args=(role, topic, player), daemon=True).start()
            return f"Building your end-to-end job readiness roadmap for {role}."

        if action == "interview_prep":
            threading.Thread(target=_run_interview_quiz, args=(role, player), daemon=True).start()
            return f"Starting a mock interview quiz for {role} on your screen."

        return f"Unknown career_coach action '{action}'."
    except Exception as exc:
        return f"Career coach error: {exc}"
