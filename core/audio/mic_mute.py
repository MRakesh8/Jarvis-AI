"""
core/audio/mic_mute.py — Reversible Windows system-level microphone mute controller.

Uses pycaw (IAudioEndpointVolume on the default capture endpoint) to:
  1. Query and record the previous system mute state before muting.
  2. Mute the Windows microphone device and verify via GetMute().
  3. Restore the previous state safely on unmute (never unmuting a mic that
     was already muted by the user prior to JARVIS muting it).
  4. Never modify Windows privacy permissions, registry, or disable devices.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Callable, Optional


@dataclass
class MicMuteResult:
    jarvis_muted: bool
    system_muted: Optional[bool]
    system_supported: bool
    restored_previous: bool = False
    previous_system_muted: Optional[bool] = None
    label: str = "MIC ACTIVE"
    detail: str = ""


class _PycawEndpointBackend:
    """Thin wrapper over pycaw default microphone IAudioEndpointVolume."""

    def _get_volume(self):
        import comtypes
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

        comtypes.CoInitialize()
        dev = AudioUtilities.GetMicrophone()
        if dev is None:
            raise RuntimeError("No default microphone device found.")
        iface = dev.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None)
        return iface.QueryInterface(IAudioEndpointVolume)

    def get_mute(self) -> bool:
        vol = self._get_volume()
        return bool(vol.GetMute())

    def set_mute(self, muted: bool) -> None:
        vol = self._get_volume()
        vol.SetMute(1 if muted else 0, None)


class SystemMicController:
    """Coordinates JARVIS capture mute with reversible Windows device mute."""

    def __init__(self, backend: Optional[Any] = None):
        self._backend = backend or _PycawEndpointBackend()
        self._lock = threading.RLock()
        self._jarvis_muted = False
        self._prev_sys_muted: Optional[bool] = None
        self._last_sys_supported = False
        self._last_sys_muted: Optional[bool] = None

    @property
    def is_muted(self) -> bool:
        with self._lock:
            return self._jarvis_muted

    @property
    def system_muted(self) -> Optional[bool]:
        with self._lock:
            return self._last_sys_muted

    @property
    def system_supported(self) -> bool:
        with self._lock:
            return self._last_sys_supported

    def ui_label(self) -> str:
        with self._lock:
            if not self._jarvis_muted:
                return "MIC ACTIVE"
            if self._last_sys_supported and self._last_sys_muted is True:
                return "SYSTEM MIC MUTED"
            return "MIC MUTED — JARVIS"

    def strip_label(self) -> str:
        with self._lock:
            if not self._jarvis_muted:
                return "MIC · LIVE"
            if self._last_sys_supported and self._last_sys_muted is True:
                return "SYSTEM MIC MUTED"
            return "SYSTEM MIC MUTE UNAVAILABLE"

    def mute(self) -> MicMuteResult:
        """Stop JARVIS listening and mute the Windows microphone if supported."""
        with self._lock:
            self._jarvis_muted = True
            prev: Optional[bool] = None
            try:
                prev = bool(self._backend.get_mute())
                self._prev_sys_muted = prev
                self._backend.set_mute(True)
                verified = bool(self._backend.get_mute())
                self._last_sys_supported = True
                self._last_sys_muted = verified
                if verified:
                    return MicMuteResult(
                        jarvis_muted=True,
                        system_muted=True,
                        system_supported=True,
                        previous_system_muted=prev,
                        label="SYSTEM MIC MUTED",
                        detail="System microphone muted and verified.",
                    )
                return MicMuteResult(
                    jarvis_muted=True,
                    system_muted=False,
                    system_supported=False,
                    previous_system_muted=prev,
                    label="MIC MUTED — JARVIS",
                    detail="JARVIS capture stopped; system mute could not be verified.",
                )
            except Exception as exc:
                self._last_sys_supported = False
                self._last_sys_muted = None
                return MicMuteResult(
                    jarvis_muted=True,
                    system_muted=None,
                    system_supported=False,
                    previous_system_muted=prev,
                    label="MIC MUTED — JARVIS",
                    detail=f"JARVIS capture stopped; system-wide microphone mute unavailable ({exc}).",
                )

    def unmute(self) -> MicMuteResult:
        """Resume JARVIS listening and safely restore prior Windows mic state."""
        with self._lock:
            self._jarvis_muted = False
            prev = self._prev_sys_muted
            self._prev_sys_muted = None

            if prev is None:
                # We never mutated system mute (or backend was unavailable)
                try:
                    cur = bool(self._backend.get_mute())
                    self._last_sys_supported = True
                    self._last_sys_muted = cur
                except Exception:
                    cur = None
                    self._last_sys_supported = False
                    self._last_sys_muted = None
                return MicMuteResult(
                    jarvis_muted=False,
                    system_muted=cur,
                    system_supported=self._last_sys_supported,
                    restored_previous=False,
                    previous_system_muted=None,
                    label="MIC ACTIVE",
                    detail="JARVIS microphone active.",
                )

            if prev is True:
                # User had the system mic muted BEFORE JARVIS muted it — do NOT force it on!
                try:
                    cur = bool(self._backend.get_mute())
                    self._last_sys_supported = True
                    self._last_sys_muted = cur
                except Exception:
                    cur = True
                return MicMuteResult(
                    jarvis_muted=False,
                    system_muted=cur,
                    system_supported=True,
                    restored_previous=True,
                    previous_system_muted=True,
                    label="MIC ACTIVE",
                    detail="JARVIS listening resumed; preserved prior user system mute.",
                )

            try:
                self._backend.set_mute(False)
                verified_after = bool(self._backend.get_mute())
                self._last_sys_supported = True
                self._last_sys_muted = verified_after
                return MicMuteResult(
                    jarvis_muted=False,
                    system_muted=verified_after,
                    system_supported=True,
                    restored_previous=True,
                    previous_system_muted=False,
                    label="MIC ACTIVE",
                    detail="Microphone active; previous system state restored.",
                )
            except Exception as exc:
                self._last_sys_supported = False
                self._last_sys_muted = None
                return MicMuteResult(
                    jarvis_muted=False,
                    system_muted=None,
                    system_supported=False,
                    restored_previous=False,
                    previous_system_muted=prev,
                    label="MIC ACTIVE",
                    detail=f"JARVIS listening resumed; system mic restore failed ({exc}).",
                )
