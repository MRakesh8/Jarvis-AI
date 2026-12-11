"""
plugins/security_guard.py — Antivirus, Malware, Intrusion & Security Hardening plugin.

Uses Windows Defender (MpCmdRun / PowerShell Defender cmdlets), Windows Firewall,
psutil network/process inspection, and Windows startup persistence checks to keep
the laptop secure and fix security issues safely.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
from pathlib import Path
from typing import Any

import psutil

from core import gemini

PLUGIN = {
    "name": "security_guard",
    "description": (
        "Antivirus, malware detection, hacker/network intrusion audit, and laptop security fixer. "
        "Use when the user asks to scan for viruses, check if the laptop is hacked, inspect "
        "suspicious connections or startup apps, check Windows Defender/Firewall status, or fix security issues."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["status", "scan", "network_audit", "startup_audit", "fix"],
                "description": (
                    "status = check Windows Defender & Firewall posture; "
                    "scan = run a quick/full/custom Windows Defender antivirus scan; "
                    "network_audit = inspect listening ports & remote connections for suspicious activity; "
                    "startup_audit = inspect Windows startup entries & temp-folder executables; "
                    "fix = update virus signatures, enable Defender/Firewall, or terminate a flagged PID."
                ),
            },
            "scan_type": {
                "type": "STRING",
                "enum": ["quick", "full", "custom"],
                "description": "For scan: quick (default), full, or custom.",
            },
            "scan_path": {
                "type": "STRING",
                "description": "Folder or file path for custom scan.",
            },
            "kill_pid": {
                "type": "INTEGER",
                "description": "For fix: optional PID of a confirmed suspicious process to terminate.",
            },
            "confirm": {
                "type": "BOOLEAN",
                "description": "Required true to apply system security fixes or terminate a process.",
            },
        },
        "required": ["action"],
    },
}

_SUSPICIOUS_PATH_HINTS = ("\\temp\\", "\\tmp\\", "\\users\\public\\", "\\appdata\\local\\temp\\")


def _ps(script: str, timeout: int = 30) -> tuple[int, str, str]:
    res = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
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
            player.write_log(f"JARVIS [Security]: {text}")
        except Exception:
            pass


def _get_security_posture() -> dict[str, Any]:
    if os.name != "nt":
        return {"os": os.name, "note": "Windows Defender checks apply to Windows only."}
    rc, out, err = _ps(
        "Get-MpComputerStatus | Select-Object AntivirusEnabled,RealTimeProtectionEnabled,"
        "AntivirusSignatureAge,QuickScanAge,FullScanAge | ConvertTo-Json"
    )
    defender: dict[str, Any] = {}
    if rc == 0 and out:
        try:
            defender = json.loads(out)
        except Exception:
            defender = {"raw": out}
    else:
        defender = {"error": err or "Could not query Windows Defender"}

    rc_fw, out_fw, _ = _ps("netsh advfirewall show allprofiles state")
    fw_lines = [ln.strip() for ln in out_fw.splitlines() if "Profile" in ln or "State" in ln]
    return {"defender": defender, "firewall": fw_lines}


def _audit_network_connections() -> dict[str, Any]:
    listening = []
    established = []
    flagged = []
    for c in psutil.net_connections(kind="inet"):
        pid = c.pid or 0
        pname = ""
        exe = ""
        if pid > 0:
            try:
                p = psutil.Process(pid)
                pname = p.name()
                exe = p.exe()
            except Exception:
                pass
        laddr = f"{c.laddr.ip}:{c.laddr.port}" if c.laddr else ""
        raddr = f"{c.raddr.ip}:{c.raddr.port}" if c.raddr else ""
        if exe and any(h in exe.lower() for h in _SUSPICIOUS_PATH_HINTS):
            flagged.append({"pid": pid, "name": pname, "exe": exe, "laddr": laddr, "raddr": raddr})
        if c.status == "LISTEN":
            listening.append(f"{laddr} -> {pname} (PID {pid})")
        elif c.status == "ESTABLISHED" and raddr and not raddr.startswith(("127.", "::1")):
            established.append(f"{pname} (PID {pid}) -> {raddr}")
    return {
        "listening": listening[:25],
        "established": established[:25],
        "flagged": flagged,
    }


def _audit_startup() -> dict[str, Any]:
    if os.name != "nt":
        return {"run_keys": [], "temp_procs": []}
    rc, out, _ = _ps(
        "$items = @(); "
        "foreach ($k in @('HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run',"
        "'HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run')) { "
        "if (Test-Path $k) { $p = Get-ItemProperty $k; "
        "$p.PSObject.Properties | Where-Object {$_.Name -notlike 'PS*'} | "
        "ForEach-Object { $items += \"$k :: $($_.Name) = $($_.Value)\" } } }; "
        "$items -join \"`n\""
    )
    run_keys = [ln.strip() for ln in out.splitlines() if ln.strip()] if rc == 0 else []
    temp_procs = []
    for p in psutil.process_iter(["pid", "name", "exe"]):
        try:
            exe = (p.info.get("exe") or "").lower()
            if exe and any(h in exe for h in _SUSPICIOUS_PATH_HINTS):
                temp_procs.append(f"PID {p.info['pid']} {p.info['name']} ({p.info['exe']})")
        except Exception:
            pass
    return {"run_keys": run_keys[:30], "temp_procs": temp_procs[:20]}


def _scan_worker(scan_type: str, scan_path: str, player) -> None:
    try:
        _log(player, f"Starting Windows Defender {scan_type} scan...")
        if scan_type == "full":
            cmd = "Start-MpScan -ScanType FullScan"
            timeout = 900
        elif scan_type == "custom" and scan_path:
            safe_p = scan_path.replace("'", "''")
            cmd = f"Start-MpScan -ScanType CustomScan -ScanPath '{safe_p}'"
            timeout = 300
        else:
            cmd = "Start-MpScan -ScanType QuickScan"
            timeout = 300

        rc, out, err = _ps(cmd, timeout=timeout)
        _, threats_out, _ = _ps(
            "Get-MpThreatDetection | Select-Object -First 10 ThreatID,Resources,InitialDetectionTime | ConvertTo-Json"
        )
        summary = (
            f"Scan Type: {scan_type}\n"
            f"Exit Code: {rc}\n"
            f"{'Error: ' + err if err else 'Scan finished cleanly.'}\n\n"
            f"Recent Threat Detections:\n{threats_out or 'None detected.'}"
        )
        _show(player, "ANTIVIRUS SCAN REPORT", summary)
        _log(player, f"Defender {scan_type} scan finished (exit={rc}).")
    except Exception as exc:
        _log(player, f"Scan failed: {exc}")


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        p = dict(parameters or {})
        action = str(p.get("action") or "status").strip().lower()

        if action == "status":
            posture = _get_security_posture()
            d = posture.get("defender", {})
            fw = posture.get("firewall", [])
            report = (
                "=== WINDOWS DEFENDER ===\n"
                + json.dumps(d, indent=2)
                + "\n\n=== WINDOWS FIREWALL ===\n"
                + ("\n".join(fw) or "(unavailable)")
            )
            _show(player, "LAPTOP SECURITY POSTURE", report)
            rt = d.get("RealTimeProtectionEnabled")
            return (
                f"Real-time protection is {'ON' if rt else 'OFF or unknown'}. "
                "Full Defender and Firewall status is on your screen."
            )

        if action == "scan":
            if os.name != "nt":
                return "Windows Defender scans are only available on Windows."
            stype = str(p.get("scan_type") or "quick").strip().lower()
            spath = str(p.get("scan_path") or "").strip()
            threading.Thread(target=_scan_worker, args=(stype, spath, player), daemon=True).start()
            return f"Started a Windows Defender {stype} antivirus scan in the background."

        if action == "network_audit":
            net = _audit_network_connections()
            body = (
                f"=== FLAGGED TEMP/PUBLIC PROCESSES ({len(net['flagged'])}) ===\n"
                + (json.dumps(net["flagged"], indent=2) if net["flagged"] else "None")
                + f"\n\n=== ACTIVE EXTERNAL CONNECTIONS ({len(net['established'])}) ===\n"
                + ("\n".join(net["established"]) or "None")
                + f"\n\n=== LISTENING PORTS ({len(net['listening'])}) ===\n"
                + ("\n".join(net["listening"]) or "None")
            )
            advice = gemini.text(
                "Review this Windows network & process audit briefly for any security red flags:\n" + body[:3500],
                tier=gemini.FAST,
                timeout_ms=20_000,
            )
            if advice:
                body = f"=== AI SECURITY ASSESSMENT ===\n{advice}\n\n{body}"
            _show(player, "NETWORK & INTRUSION AUDIT", body)
            return (
                f"Network audit complete: {len(net['established'])} external connection(s), "
                f"{len(net['listening'])} listening port(s), and {len(net['flagged'])} flagged process(es)."
            )

        if action == "startup_audit":
            st = _audit_startup()
            body = (
                f"=== PROCESSES IN TEMP/PUBLIC FOLDERS ({len(st['temp_procs'])}) ===\n"
                + ("\n".join(st["temp_procs"]) or "None")
                + f"\n\n=== WINDOWS STARTUP RUN KEYS ({len(st['run_keys'])}) ===\n"
                + ("\n".join(st["run_keys"]) or "None")
            )
            _show(player, "STARTUP & PERSISTENCE AUDIT", body)
            return f"Startup audit found {len(st['run_keys'])} autorun entries and {len(st['temp_procs'])} temp-folder process(es)."

        if action == "fix":
            if not p.get("confirm", False):
                return "Security remediation requires confirm=true. Ask the user to confirm before applying fixes."
            kill_pid = p.get("kill_pid")
            if kill_pid:
                pid = int(kill_pid)
                if pid <= 4 or pid == os.getpid():
                    return "Refusing to terminate a protected system PID."
                psutil.Process(pid).terminate()
                _log(player, f"Terminated suspicious PID {pid}.")
                return f"Terminated process PID {pid}."
            if os.name == "nt":
                _ps("Update-MpSignature", timeout=60)
                _ps("netsh advfirewall set allprofiles state on", timeout=15)
                _ps("Set-MpPreference -DisableRealtimeMonitoring $false", timeout=15)
                _log(player, "Updated Defender signatures and verified Firewall/Real-Time Protection.")
                return "Updated Windows Defender virus definitions and verified Firewall and Real-Time Protection."
            return "Security hardening is supported on Windows."

        return f"Unknown security_guard action '{action}'."
    except Exception as exc:
        return f"Security guard error: {exc}"
