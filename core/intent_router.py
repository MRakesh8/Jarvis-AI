"""
core/intent_router.py — Lightweight intent classification for action-first routing.

Distinguishes:
  1. search_web           — explicit web search ("search google for ...", "look up ...")
  2. find_info            — informational question ("what is ...", "who is ...", "how to ...")
  3. open_website         — explicit URL / website ("open youtube.com", "go to https://...")
  4. launch_app           — launch an installed app ("open Antigravity", "open Antigravity app", "launch VS Code")
  5. interact_running_app — focus/switch/click/type/close an already-running app
  6. general              — anything else
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from core import win_apps

INTENT_SEARCH_WEB = "search_web"
INTENT_FIND_INFO = "find_info"
INTENT_OPEN_WEBSITE = "open_website"
INTENT_LAUNCH_APP = "launch_app"
INTENT_INTERACT_RUNNING_APP = "interact_running_app"
INTENT_GENERAL = "general"

_URL_RE = re.compile(
    r"(?:https?://|www\.|\b[a-z0-9-]+\.(?:com|org|net|io|dev|ai|edu|gov|co|in|uk)\b)",
    re.IGNORECASE,
)
_WEBSITE_NOUN_RE = re.compile(
    r"\b(?:website|web\s+page|webpage|site|url|link)\b",
    re.IGNORECASE,
)
_SEARCH_WEB_RE = re.compile(
    r"^(?:please\s+)?(?:jarvis[,\s]+)?(?:search(?:\s+the\s+web)?|google|bing|duckduckgo|look\s+up|find\s+online)\b",
    re.IGNORECASE,
)
_FIND_INFO_RE = re.compile(
    r"^(?:please\s+)?(?:jarvis[,\s]+)?(?:what\s+is|who\s+is|where\s+is|when\s+did|why\s+does|how\s+does|how\s+to|tell\s+me\s+about|explain|define)\b",
    re.IGNORECASE,
)
_INTERACT_RE = re.compile(
    r"^(?:please\s+)?(?:jarvis[,\s]+)?(?:switch\s+to|focus|bring\s+.+?\s+to\s+(?:front|focus)|activate|minimize|maximize|close|quit|exit|click|double\s+click|right\s+click|scroll|type)\b",
    re.IGNORECASE,
)
_LAUNCH_APP_RE = re.compile(
    r"^(?:please\s+)?(?:jarvis[,\s]+)?(?:open|launch|start|run)\s+(?:the\s+)?(.+?)\s*$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class IntentResult:
    intent: str
    target: str = ""
    preferred_tool: str = ""


def classify_user_intent(text: str) -> IntentResult:
    """Classify a user command into one of the core desktop/web intents."""
    raw = (text or "").strip()
    if not raw:
        return IntentResult(intent=INTENT_GENERAL)

    if _SEARCH_WEB_RE.match(raw):
        return IntentResult(intent=INTENT_SEARCH_WEB, target=raw, preferred_tool="web_search")

    if _FIND_INFO_RE.match(raw):
        return IntentResult(intent=INTENT_FIND_INFO, target=raw, preferred_tool="web_search")

    if _INTERACT_RE.match(raw):
        return IntentResult(intent=INTENT_INTERACT_RUNNING_APP, target=raw, preferred_tool="desktop_interaction")

    m = _LAUNCH_APP_RE.match(raw)
    if m:
        candidate = m.group(1).strip().strip(".!?\"'")
        if _URL_RE.search(candidate) or _WEBSITE_NOUN_RE.search(candidate):
            return IntentResult(intent=INTENT_OPEN_WEBSITE, target=candidate, preferred_tool="browser_control")
        app_name = win_apps.normalize_app_query(candidate) or candidate
        return IntentResult(intent=INTENT_LAUNCH_APP, target=app_name, preferred_tool="open_app")

    return IntentResult(intent=INTENT_GENERAL, target=raw)
