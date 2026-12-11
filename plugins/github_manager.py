"""
plugins/github_manager.py — GitHub & Repository Intelligence plugin.

Handles local git status/push, GitHub repo inspection, project health checks,
and AI-powered improvement suggestions via `core.gemini`.
"""
from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path
from typing import Any

import requests

from core import gemini
from memory.config_manager import get_plugin_config

PLUGIN = {
    "name": "github_manager",
    "description": (
        "Manage GitHub repositories, profile, and local git projects. Use to fetch the user's "
        "authenticated GitHub profile details ('profile') or list their repositories ('my_repos') "
        "using their saved GitHub access token, check git status/health, commit and push code, "
        "or inspect a repo and suggest improvements."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["profile", "my_repos", "status", "push", "analyze_repo", "project_health"],
                "description": (
                    "profile = get authenticated user's GitHub profile details (name, username, bio, followers, repos); "
                    "my_repos = list authenticated user's GitHub repositories; "
                    "status = local git status & recent commits; push = stage, commit & push to GitHub; "
                    "analyze_repo = review a local or GitHub repo and suggest improvements; "
                    "project_health = summarize open issues/PRs and repo momentum."
                ),
            },
            "repo_path": {
                "type": "STRING",
                "description": "Local path to git repository (defaults to current working directory).",
            },
            "repo_slug": {
                "type": "STRING",
                "description": "GitHub repository in 'owner/repo' format or full https://github.com/owner/repo URL.",
            },
            "commit_message": {
                "type": "STRING",
                "description": "Commit message for push (auto-generated if omitted).",
            },
            "confirm": {
                "type": "BOOLEAN",
                "description": "Set true to execute git push after reviewing status.",
            },
        },
        "required": ["action"],
    },
}

PLUGIN_SETTINGS = {
    "namespace": "github_manager",
    "title": "GitHub Manager",
    "fields": [
        {"key": "github_token", "label": "GitHub Personal Access Token (optional, for private repos/higher rate limit)", "secret": True},
        {"key": "default_owner", "label": "Default GitHub Username / Org", "secret": False},
    ],
}


def _cfg() -> dict[str, Any]:
    return get_plugin_config("github_manager") or {}


def _headers() -> dict[str, str]:
    tok = str(_cfg().get("github_token") or os.environ.get("GITHUB_TOKEN") or "").strip()
    h = {"Accept": "application/vnd.github+json", "User-Agent": "JARVIS-AI"}
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


def _parse_slug(raw: str) -> str:
    s = (raw or "").strip().rstrip("/")
    if "github.com/" in s:
        s = s.split("github.com/", 1)[1]
    if s.endswith(".git"):
        s = s[:-4]
    parts = [p for p in s.split("/") if p]
    if len(parts) >= 2:
        return f"{parts[0]}/{parts[1]}"
    owner = str(_cfg().get("default_owner") or "").strip()
    if owner and len(parts) == 1:
        return f"{owner}/{parts[0]}"
    return ""


def _run_git(cwd: Path, *args: str, timeout: int = 20) -> tuple[int, str, str]:
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return res.returncode, (res.stdout or "").strip(), (res.stderr or "").strip()


def _show(player, title: str, text: str) -> None:
    if player is not None:
        try:
            player.show_content(title, text)
        except Exception:
            pass


def _log(player, text: str) -> None:
    if player is not None:
        try:
            player.write_log(f"JARVIS [GitHub]: {text}")
        except Exception:
            pass


def _analyze_repo_worker(slug: str, repo_path: Path | None, player) -> None:
    try:
        context_parts: list[str] = []
        title = slug or (repo_path.name if repo_path else "Repository")

        if slug:
            base = f"https://api.github.com/repos/{slug}"
            r = requests.get(base, headers=_headers(), timeout=12)
            if r.status_code == 200:
                info = r.json()
                context_parts.append(
                    f"Repo: {info.get('full_name')} | Stars: {info.get('stargazers_count')} | "
                    f"Language: {info.get('language')} | Open issues: {info.get('open_issues_count')}\n"
                    f"Description: {info.get('description') or 'None'}"
                )
            rm = requests.get(f"{base}/readme", headers={**_headers(), "Accept": "application/vnd.github.raw+json"}, timeout=12)
            if rm.status_code == 200:
                context_parts.append("README excerpt:\n" + rm.text[:3500])
            cm = requests.get(f"{base}/commits?per_page=8", headers=_headers(), timeout=12)
            if cm.status_code == 200 and isinstance(cm.json(), list):
                commits = [f"- {c['commit']['message'].splitlines()[0]}" for c in cm.json() if isinstance(c, dict)]
                context_parts.append("Recent commits:\n" + "\n".join(commits))

        if repo_path and repo_path.exists():
            rc, st, _ = _run_git(repo_path, "status", "-sb")
            rc2, log_out, _ = _run_git(repo_path, "log", "-n", "8", "--oneline")
            files = [p.name for p in sorted(repo_path.iterdir())[:40]]
            context_parts.append(f"Local files: {', '.join(files)}")
            if rc == 0:
                context_parts.append(f"Git status:\n{st}")
            if rc2 == 0:
                context_parts.append(f"Recent local commits:\n{log_out}")
            readme = repo_path / "README.md"
            if not readme.exists():
                readme = repo_path / "readme.md"
            if readme.exists():
                context_parts.append("Local README:\n" + readme.read_text(encoding="utf-8", errors="ignore")[:3000])

        if not context_parts:
            _show(player, "GITHUB ANALYSIS", f"Could not read repository data for '{title}'.")
            return

        prompt = (
            "You are a senior Staff Engineer and Career Mentor reviewing a developer's repository.\n"
            "Analyze the repo below and provide:\n"
            "1. Project Health & Architecture Summary\n"
            "2. Top 5 High-Impact Improvements (code quality, tests, error handling, deployment, README/screenshots)\n"
            "3. Job-Portfolio & Resume Angle (how to pitch this project to recruiters + 1 LinkedIn post idea)\n\n"
            + "\n\n".join(context_parts)
        )
        analysis = gemini.text(prompt, tier=gemini.SMART, timeout_ms=45_000) or "\n\n".join(context_parts)
        _show(player, f"REPO REVIEW: {title}", analysis)
        _log(player, f"Repository review ready for {title}.")
    except Exception as exc:
        _log(player, f"Analysis failed: {exc}")


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        p = dict(parameters or {})
        action = str(p.get("action") or "status").strip().lower()
        repo_path = Path(str(p.get("repo_path") or os.getcwd())).expanduser()
        slug = _parse_slug(str(p.get("repo_slug") or ""))

        if action == "profile":
            tok = str(_cfg().get("github_token") or os.environ.get("GITHUB_TOKEN") or "").strip()
            if not tok:
                return "No GitHub token found. Save your Personal Access Token in Settings -> Plugins -> GitHub Manager."
            r = requests.get("https://api.github.com/user", headers=_headers(), timeout=12)
            if r.status_code != 200:
                return f"GitHub API rejected the token (HTTP {r.status_code}). Check your GitHub token in Plugin Settings."
            u = r.json()
            summary = (
                f"Name: {u.get('name') or u.get('login')}\n"
                f"Username: @{u.get('login')}\n"
                f"Bio: {u.get('bio') or 'None'}\n"
                f"Location: {u.get('location') or 'Not set'}\n"
                f"Public Repos: {u.get('public_repos', 0)} | Private Repos: {u.get('total_private_repos', 0)}\n"
                f"Followers: {u.get('followers', 0)} | Following: {u.get('following', 0)}\n"
                f"Profile URL: {u.get('html_url')}"
            )
            _show(player, f"GITHUB PROFILE: @{u.get('login')}", summary)
            return (
                f"Your GitHub account is @{u.get('login')} ({u.get('name') or u.get('login')}), "
                f"with {u.get('public_repos', 0)} public repos and {u.get('followers', 0)} followers. "
                "Full profile details are on screen."
            )

        if action == "my_repos":
            tok = str(_cfg().get("github_token") or os.environ.get("GITHUB_TOKEN") or "").strip()
            if not tok:
                return "No GitHub token found. Save your Personal Access Token in Settings -> Plugins -> GitHub Manager."
            r = requests.get(
                "https://api.github.com/user/repos?sort=updated&per_page=15",
                headers=_headers(),
                timeout=12,
            )
            if r.status_code != 200:
                return f"GitHub API returned HTTP {r.status_code}."
            repos = r.json() if isinstance(r.json(), list) else []
            lines = [
                f"- {rp.get('full_name')} [{rp.get('language') or 'N/A'}] ★{rp.get('stargazers_count', 0)}"
                + (" (private)" if rp.get("private") else "")
                for rp in repos
            ]
            body = "=== YOUR RECENT GITHUB REPOSITORIES ===\n" + ("\n".join(lines) or "(none)")
            _show(player, "MY GITHUB REPOS", body)
            return f"Listed {len(repos)} recent GitHub repositories on your screen."

        if action == "status":
            if not (repo_path / ".git").exists():
                return f"'{repo_path}' is not a git repository."
            rc, st, err = _run_git(repo_path, "status", "-sb")
            _, log_out, _ = _run_git(repo_path, "log", "-n", "5", "--oneline")
            if rc != 0:
                return f"Git status failed: {err}"
            summary = f"=== GIT STATUS ({repo_path.name}) ===\n{st}\n\n=== RECENT COMMITS ===\n{log_out}"
            _show(player, f"GIT STATUS: {repo_path.name}", summary)
            changed = max(0, len(st.splitlines()) - 1)
            return f"Repository {repo_path.name} has {changed} uncommitted change(s). Details are on screen."

        if action == "push":
            if not (repo_path / ".git").exists():
                return f"'{repo_path}' is not a git repository."
            _, st, _ = _run_git(repo_path, "status", "--porcelain")
            if not p.get("confirm", False):
                _show(player, "GIT PUSH PREVIEW", f"Repo: {repo_path}\n\nPending changes:\n{st or '(clean working tree — will push existing commits)'}")
                return "Previewed pending git changes on screen. Confirm to proceed with commit and push."
            if st:
                msg = str(p.get("commit_message") or "").strip()
                if not msg:
                    msg = gemini.text(
                        f"Write a concise 1-line conventional git commit message for these changes:\n{st[:1500]}",
                        tier=gemini.FAST,
                        timeout_ms=15_000,
                    ) or "chore: update project files"
                    msg = msg.splitlines()[0].strip().strip('"`')[:72]
                rc_add, _, err_add = _run_git(repo_path, "add", "-A")
                if rc_add != 0:
                    return f"git add failed: {err_add}"
                rc_ci, _, err_ci = _run_git(repo_path, "commit", "-m", msg)
                if rc_ci != 0 and "nothing to commit" not in err_ci.lower():
                    return f"git commit failed: {err_ci}"
            rc_push, out_push, err_push = _run_git(repo_path, "push", timeout=45)
            if rc_push != 0:
                return f"git push failed: {err_push or out_push}"
            _log(player, f"Pushed {repo_path.name} to GitHub.")
            return f"Successfully pushed {repo_path.name} to GitHub."

        if action == "analyze_repo":
            if not slug and not (repo_path / ".git").exists():
                return "Provide a GitHub repo_slug (owner/repo) or a local git repo_path."
            threading.Thread(
                target=_analyze_repo_worker,
                args=(slug, repo_path if (repo_path / ".git").exists() else None, player),
                daemon=True,
            ).start()
            return f"Analyzing repository {slug or repo_path.name}; suggestions will appear on screen shortly."

        if action == "project_health":
            if not slug:
                # Try reading origin remote from local repo
                if (repo_path / ".git").exists():
                    rc, url, _ = _run_git(repo_path, "remote", "get-url", "origin")
                    if rc == 0:
                        slug = _parse_slug(url)
            if not slug:
                return "Provide a GitHub repo_slug (owner/repo) to check project health."
            r = requests.get(f"https://api.github.com/repos/{slug}", headers=_headers(), timeout=12)
            if r.status_code != 200:
                return f"GitHub API returned {r.status_code} for {slug}."
            d = r.json()
            summary = (
                f"Repository: {d.get('full_name')}\n"
                f"Default Branch: {d.get('default_branch')}\n"
                f"Stars: {d.get('stargazers_count')} | Forks: {d.get('forks_count')}\n"
                f"Open Issues/PRs: {d.get('open_issues_count')}\n"
                f"Last Pushed: {d.get('pushed_at')}\n"
                f"URL: {d.get('html_url')}"
            )
            _show(player, f"HEALTH: {slug}", summary)
            return f"{slug} has {d.get('open_issues_count')} open issues/PRs and was last pushed at {d.get('pushed_at')}."

        return f"Unknown github_manager action '{action}'."
    except Exception as exc:
        return f"GitHub manager error: {exc}"
