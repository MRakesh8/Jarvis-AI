"""
core/friday_intelligence.py — Friday Mark 2 Intelligence Layer for JARVIS.

Adds 3 production-grade cognitive systems inspired by Friday Mark 2:
  1. ReflectionEngine: Zero-cost user-correction gate + tool-failure self-critique
     storing structured procedural lessons {trigger, fix, confidence}.
  2. EventConflictEngine: Fast regex natural-language event extraction +
     mathematical schedule conflict detection (~10ms, zero LLM).
  3. SemanticDecayMemory: 45-day half-life temporal confidence decay for inferred
     facts (explicitly stated or 5x-reinforced facts are immune).
"""
from __future__ import annotations

import math
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
BRAIN_DB_PATH = BASE_DIR / "memory" / "friday_brain.db"
_DB_LOCK = threading.Lock()

_CORRECTION_RE = re.compile(
    r"\b(that'?s wrong|wrong answer|not what i asked|i meant|don'?t do that|"
    r"stop doing|you misunderstood|actually i wanted|no,\s*i)\b|"
    r"(தவறு|அப்படி இல்ல|அது இல்ல)",
    re.IGNORECASE,
)

_TIME_RE = re.compile(
    r"\b(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b",
    re.IGNORECASE,
)

_DAY_KEYWORDS = {
    "today": 0,
    "tomorrow": 1,
    "day after tomorrow": 2,
    "monday": "weekday:0",
    "tuesday": "weekday:1",
    "wednesday": "weekday:2",
    "thursday": "weekday:3",
    "friday": "weekday:4",
    "saturday": "weekday:5",
    "sunday": "weekday:6",
}

_EVENT_CUE_RE = re.compile(
    r"\b(meeting|call|appointment|dentist|interview|demo|standup|flight|class|exam|reminder|schedule)\b",
    re.IGNORECASE,
)


def init_brain_db(db_path: Path = BRAIN_DB_PATH) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with _DB_LOCK, closing(sqlite3.connect(db_path, timeout=10.0)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lessons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trigger TEXT NOT NULL,
                fix TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'correction',
                confidence REAL NOT NULL DEFAULT 0.85,
                created_at REAL NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                start_ts REAL NOT NULL,
                end_ts REAL NOT NULL,
                source_text TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS semantic_facts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fact TEXT NOT NULL UNIQUE,
                confidence REAL NOT NULL DEFAULT 0.75,
                stated INTEGER NOT NULL DEFAULT 0,
                reinforcements INTEGER NOT NULL DEFAULT 1,
                updated_at REAL NOT NULL
            )
            """
        )
        conn.commit()


# ── 1. Self-Critique & Procedural Lessons ───────────────────────────────────

def is_user_correction(text: str) -> bool:
    """Zero-cost regex gate detecting when the user corrects JARVIS."""
    return bool(_CORRECTION_RE.search(text or ""))


def record_lesson(
    trigger: str,
    fix: str,
    *,
    source: str = "correction",
    confidence: float = 0.85,
    db_path: Path = BRAIN_DB_PATH,
) -> dict[str, Any]:
    init_brain_db(db_path)
    now = time.time()
    trig = str(trigger or "").strip()[:240]
    fx = str(fix or "").strip()[:400]
    conf = max(0.1, min(1.0, float(confidence)))
    with _DB_LOCK, closing(sqlite3.connect(db_path, timeout=10.0)) as conn:
        cur = conn.execute(
            "INSERT INTO lessons (trigger, fix, source, confidence, created_at) VALUES (?, ?, ?, ?, ?)",
            (trig, fx, source, conf, now),
        )
        conn.commit()
        lid = cur.lastrowid
    return {"id": lid, "trigger": trig, "fix": fx, "source": source, "confidence": conf}


def on_tool_failure(tool_name: str, error: str, db_path: Path = BRAIN_DB_PATH) -> dict[str, Any]:
    """Record a procedural lesson when a tool fails so JARVIS adapts."""
    return record_lesson(
        trigger=f"tool:{tool_name}",
        fix=f"Handle or verify before calling {tool_name}: {str(error)[:200]}",
        source="tool_failure",
        confidence=0.80,
        db_path=db_path,
    )


def get_relevant_lessons(limit: int = 6, db_path: Path = BRAIN_DB_PATH) -> list[dict[str, Any]]:
    init_brain_db(db_path)
    with _DB_LOCK, closing(sqlite3.connect(db_path, timeout=10.0)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, trigger, fix, source, confidence, created_at FROM lessons ORDER BY created_at DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
    return [dict(r) for r in rows]


# ── 2. Natural-Language Event Extraction & Conflict Linter ──────────────────

def _parse_event_datetime(text: str, now: datetime | None = None) -> tuple[datetime, datetime] | None:
    ref = now or datetime.now()
    low = (text or "").lower()
    target_date = ref.date()

    matched_day = False
    for kw, spec in _DAY_KEYWORDS.items():
        if kw in low:
            matched_day = True
            if isinstance(spec, int):
                target_date = (ref + timedelta(days=spec)).date()
            elif isinstance(spec, str) and spec.startswith("weekday:"):
                wd = int(spec.split(":", 1)[1])
                delta = (wd - ref.weekday()) % 7
                if delta == 0:
                    delta = 7
                target_date = (ref + timedelta(days=delta)).date()
            break

    tm = _TIME_RE.search(low)
    if not tm:
        return None
    hour = int(tm.group(1))
    minute = int(tm.group(2) or 0)
    ampm = (tm.group(3) or "").lower()

    if ampm == "pm" and hour < 12:
        hour += 12
    elif ampm == "am" and hour == 12:
        hour = 0
    elif not ampm and hour > 23:
        return None
    if hour > 23 or minute > 59:
        return None
    # Require either am/pm, HH:MM, or a day keyword so plain numbers like "3 items" aren't misread as events
    if not (ampm or tm.group(2) or matched_day):
        return None

    start_dt = datetime(target_date.year, target_date.month, target_date.day, hour, minute)
    if not matched_day and start_dt < ref - timedelta(minutes=5):
        start_dt += timedelta(days=1)
    return start_dt, start_dt + timedelta(hours=1)


def add_event(
    title: str,
    start_dt: datetime,
    end_dt: datetime | None = None,
    source_text: str = "",
    db_path: Path = BRAIN_DB_PATH,
) -> dict[str, Any]:
    init_brain_db(db_path)
    end = end_dt or (start_dt + timedelta(hours=1))
    s_ts = start_dt.timestamp()
    e_ts = end.timestamp()
    with _DB_LOCK, closing(sqlite3.connect(db_path, timeout=10.0)) as conn:
        conn.row_factory = sqlite3.Row
        overlaps = conn.execute(
            "SELECT id, title, start_ts, end_ts FROM events WHERE start_ts < ? AND end_ts > ?",
            (e_ts, s_ts),
        ).fetchall()
        cur = conn.execute(
            "INSERT INTO events (title, start_ts, end_ts, source_text, created_at) VALUES (?, ?, ?, ?, ?)",
            (title.strip()[:160], s_ts, e_ts, source_text[:300], time.time()),
        )
        conn.commit()
        ev_id = cur.lastrowid

    conflicts = [
        {
            "id": r["id"],
            "title": r["title"],
            "start": datetime.fromtimestamp(r["start_ts"]).strftime("%Y-%m-%d %H:%M"),
            "end": datetime.fromtimestamp(r["end_ts"]).strftime("%Y-%m-%d %H:%M"),
        }
        for r in overlaps
    ]
    return {
        "ok": True,
        "id": ev_id,
        "title": title.strip()[:160],
        "start": start_dt.strftime("%Y-%m-%d %H:%M"),
        "end": end.strftime("%Y-%m-%d %H:%M"),
        "conflicts": conflicts,
    }


def extract_and_save_events(
    text: str,
    *,
    now: datetime | None = None,
    db_path: Path = BRAIN_DB_PATH,
) -> dict[str, Any] | None:
    """Fast regex hot-path: detect scheduled event in natural language & check conflicts."""
    if not text or not _EVENT_CUE_RE.search(text):
        return None
    parsed = _parse_event_datetime(text, now=now)
    if not parsed:
        return None
    start_dt, end_dt = parsed
    cue = _EVENT_CUE_RE.search(text)
    title = cue.group(1).capitalize() if cue else "Scheduled Event"
    return add_event(title=f"{title}: {text.strip()[:80]}", start_dt=start_dt, end_dt=end_dt, source_text=text, db_path=db_path)


def get_upcoming_itinerary(hours: int = 48, db_path: Path = BRAIN_DB_PATH) -> list[dict[str, Any]]:
    init_brain_db(db_path)
    now_ts = time.time() - 1800
    horizon = time.time() + max(1, hours) * 3600
    with _DB_LOCK, closing(sqlite3.connect(db_path, timeout=10.0)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, title, start_ts, end_ts FROM events WHERE end_ts >= ? AND start_ts <= ? ORDER BY start_ts ASC LIMIT 20",
            (now_ts, horizon),
        ).fetchall()
    return [
        {
            "id": r["id"],
            "title": r["title"],
            "start": datetime.fromtimestamp(r["start_ts"]).strftime("%Y-%m-%d %H:%M"),
            "end": datetime.fromtimestamp(r["end_ts"]).strftime("%Y-%m-%d %H:%M"),
        }
        for r in rows
    ]


# ── 3. Temporal Memory Decay (45-Day Half-Life) ─────────────────────────────

def upsert_semantic_fact(
    fact: str,
    *,
    stated: bool = False,
    confidence: float = 0.80,
    db_path: Path = BRAIN_DB_PATH,
) -> dict[str, Any]:
    init_brain_db(db_path)
    clean = str(fact or "").strip()[:300]
    now = time.time()
    with _DB_LOCK, closing(sqlite3.connect(db_path, timeout=10.0)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT id, reinforcements, stated FROM semantic_facts WHERE fact = ?", (clean,)).fetchone()
        if row:
            reinf = int(row["reinforcements"]) + 1
            is_stated = 1 if (stated or row["stated"]) else 0
            conn.execute(
                "UPDATE semantic_facts SET reinforcements = ?, stated = ?, confidence = ?, updated_at = ? WHERE id = ?",
                (reinf, is_stated, max(confidence, 0.85 if is_stated else confidence), now, row["id"]),
            )
        else:
            conn.execute(
                "INSERT INTO semantic_facts (fact, confidence, stated, reinforcements, updated_at) VALUES (?, ?, ?, 1, ?)",
                (clean, confidence, 1 if stated else 0, now),
            )
        conn.commit()
    return {"ok": True, "fact": clean, "stated": stated}


def apply_memory_decay(
    *,
    half_life_days: float = 45.0,
    min_visible_confidence: float = 0.25,
    now_ts: float | None = None,
    db_path: Path = BRAIN_DB_PATH,
) -> dict[str, Any]:
    """Exponentially decay non-stated, unreinforced (<5) facts with 45-day half-life."""
    init_brain_db(db_path)
    now = now_ts if now_ts is not None else time.time()
    decayed = 0
    active = 0
    with _DB_LOCK, closing(sqlite3.connect(db_path, timeout=10.0)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT id, confidence, stated, reinforcements, updated_at FROM semantic_facts").fetchall()
        for r in rows:
            if r["stated"] or int(r["reinforcements"]) >= 5:
                active += 1
                continue
            age_days = max(0.0, (now - float(r["updated_at"])) / 86400.0)
            factor = math.pow(0.5, age_days / max(1.0, half_life_days))
            new_conf = round(float(r["confidence"]) * factor, 4)
            if new_conf != float(r["confidence"]):
                conn.execute("UPDATE semantic_facts SET confidence = ? WHERE id = ?", (new_conf, r["id"]))
                decayed += 1
            if new_conf >= min_visible_confidence:
                active += 1
        conn.commit()
    return {"ok": True, "decayed": decayed, "active_facts": active}


def get_brain_context_block(db_path: Path = BRAIN_DB_PATH) -> str:
    """Compact live context block (upcoming itinerary + self-learned lessons)."""
    lessons = get_relevant_lessons(limit=4, db_path=db_path)
    events = get_upcoming_itinerary(hours=48, db_path=db_path)
    parts: list[str] = []
    if events:
        ev_lines = [f"- {e['start']} -> {e['title']}" for e in events[:5]]
        parts.append("[UPCOMING ITINERARY]\n" + "\n".join(ev_lines))
    if lessons:
        ls_lines = [f"- When {l['trigger']}: {l['fix']}" for l in lessons[:4]]
        parts.append("[SELF-LEARNED LESSONS]\n" + "\n".join(ls_lines))
    return "\n\n".join(parts)
