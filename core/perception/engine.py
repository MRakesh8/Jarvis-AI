"""
core/perception/engine.py — DesktopPerceptionEngine.

On-demand desktop observation combining:
  - Multi-monitor enumeration & cursor-monitor selection via mss
  - Global & active-window-relative cursor coordinates
  - Active window bounds, title, process name, and DPI scale
  - Context-preserving cursor, active-window, custom, and expandable ROIs
  - In-memory image capture only (no permanent screenshot recording)
"""
from __future__ import annotations

import io
from datetime import datetime
from typing import Callable, List, Optional, Tuple

from core.perception.models import (
    CursorInfo,
    DesktopObservation,
    MonitorInfo,
    RegionOfInterest,
    WindowInfo,
)
from core.perception.roi import (
    compute_cursor_roi,
    compute_window_roi,
    crop_roi_from_image,
    expand_roi,
)
from core.perception.win32_probe import (
    find_monitor_for_point,
    get_active_window,
    get_cursor_position,
    get_dpi_scale,
)


def _compress_png_to_jpeg(png_bytes: bytes, max_w: int = 1280, max_h: int = 720, quality: int = 82) -> Tuple[bytes, str, int, int, int, int]:
    try:
        import PIL.Image
        img = PIL.Image.open(io.BytesIO(png_bytes)).convert("RGB")
        orig_w, orig_h = img.size
        img.thumbnail((max_w, max_h), PIL.Image.BILINEAR)
        proc_w, proc_h = img.size
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=False)
        return buf.getvalue(), "image/jpeg", orig_w, orig_h, proc_w, proc_h
    except Exception:
        return png_bytes, "image/png", 0, 0, 0, 0


class DesktopPerceptionEngine:
    """On-demand desktop perception engine (stateless, thread-safe)."""

    def __init__(
        self,
        *,
        cursor_fn: Optional[Callable[[], Optional[Tuple[int, int]]]] = None,
        window_fn: Optional[Callable[[], Optional[WindowInfo]]] = None,
        dpi_fn: Optional[Callable[[int], float]] = None,
        mss_factory: Optional[Callable[[], object]] = None,
    ):
        self._cursor_fn = cursor_fn or get_cursor_position
        self._window_fn = window_fn or get_active_window
        self._dpi_fn = dpi_fn or get_dpi_scale
        self._mss_factory = mss_factory

    def _open_mss(self):
        if self._mss_factory is not None:
            return self._mss_factory()
        import mss
        factory = getattr(mss, "MSS", mss.mss)
        return factory()

    def observe(
        self,
        *,
        capture_screen: bool = True,
        include_rois: bool = True,
        monitor_index: Optional[int] = None,
        roi_width: int = 640,
        roi_height: int = 400,
        custom_region: Optional[Tuple[int, int, int, int]] = None,
        expand_factor: float = 0.0,
    ) -> DesktopObservation:
        """Capture a single on-demand DesktopObservation."""
        ts = datetime.now().isoformat(timespec="seconds")
        errors: List[str] = []

        # 1. Cursor & active window & DPI
        cursor_pos = self._cursor_fn()
        active_win = self._window_fn()
        hwnd = active_win.hwnd if active_win else 0
        dpi_scale = float(self._dpi_fn(hwnd) or 1.0)

        monitors: List[MonitorInfo] = []
        raw_png: Optional[bytes] = None
        shot_bytes: Optional[bytes] = None
        shot_mime = "image/jpeg"
        raw_w = raw_h = proc_w = proc_h = 0
        target_mon: Optional[MonitorInfo] = None

        # 2. Monitor enumeration & optional screen grab
        try:
            with self._open_mss() as sct:
                raw_mons = list(getattr(sct, "monitors", []) or [])
                real_mons = raw_mons[1:] if len(raw_mons) > 1 else raw_mons
                for idx, m in enumerate(real_mons, start=1 if len(raw_mons) > 1 else 0):
                    monitors.append(
                        MonitorInfo(
                            index=idx,
                            left=int(m.get("left", 0)),
                            top=int(m.get("top", 0)),
                            width=int(m.get("width", 0)),
                            height=int(m.get("height", 0)),
                            is_primary=(idx == 1 or (len(real_mons) == 1)),
                            dpi_scale=dpi_scale,
                        )
                    )

                if monitor_index is not None:
                    target_mon = next((m for m in monitors if m.index == monitor_index), None)
                if target_mon is None and cursor_pos is not None:
                    target_mon = find_monitor_for_point(cursor_pos[0], cursor_pos[1], monitors)
                if target_mon is None and monitors:
                    target_mon = monitors[0]

                if capture_screen and target_mon is not None:
                    grab_rect = {
                        "left": target_mon.left,
                        "top": target_mon.top,
                        "width": target_mon.width,
                        "height": target_mon.height,
                    }
                    shot = sct.grab(grab_rect)
                    import mss.tools
                    raw_png = mss.tools.to_png(shot.rgb, shot.size)
                    shot_bytes, shot_mime, raw_w, raw_h, proc_w, proc_h = _compress_png_to_jpeg(raw_png)
        except Exception as exc:
            errors.append(f"Screen capture error: {exc}")

        # 3. Cursor metadata relative to active window & monitor
        cursor_info: Optional[CursorInfo] = None
        if cursor_pos is not None:
            cx, cy = cursor_pos
            cur_mon = find_monitor_for_point(cx, cy, monitors)
            inside = bool(active_win and active_win.contains(cx, cy))
            rel_x = (cx - active_win.left) if (active_win and inside) else None
            rel_y = (cy - active_win.top) if (active_win and inside) else None
            cursor_info = CursorInfo(
                x=cx,
                y=cy,
                monitor_index=cur_mon.index if cur_mon else (target_mon.index if target_mon else None),
                inside_active_window=inside,
                rel_x=rel_x,
                rel_y=rel_y,
            )
        else:
            errors.append("Cursor position unavailable.")

        # 4. Region-of-interest extraction
        regions: dict[str, RegionOfInterest] = {}
        if include_rois and target_mon is not None:
            source_bytes = raw_png or shot_bytes
            if cursor_info is not None:
                c_roi = compute_cursor_roi(
                    cursor_info.x,
                    cursor_info.y,
                    target_mon,
                    width=roi_width,
                    height=roi_height,
                )
                if source_bytes:
                    c_roi = crop_roi_from_image(source_bytes, c_roi, target_mon)
                regions["cursor"] = c_roi

                if expand_factor and expand_factor > 1.0:
                    e_roi = expand_roi(c_roi, target_mon, factor=expand_factor)
                    if source_bytes:
                        e_roi = crop_roi_from_image(source_bytes, e_roi, target_mon)
                    regions["expanded"] = e_roi

            if active_win is not None:
                w_roi = compute_window_roi(active_win, target_mon)
                if w_roi is not None:
                    if source_bytes:
                        w_roi = crop_roi_from_image(source_bytes, w_roi, target_mon)
                    regions["active_window"] = w_roi

            if custom_region is not None:
                cl, ct, cw, ch = custom_region
                cust = RegionOfInterest(
                    kind="custom",
                    left=max(target_mon.left, cl),
                    top=max(target_mon.top, ct),
                    width=max(1, min(cw, target_mon.width)),
                    height=max(1, min(ch, target_mon.height)),
                    monitor_index=target_mon.index,
                )
                if source_bytes:
                    cust = crop_roi_from_image(source_bytes, cust, target_mon)
                regions["custom"] = cust

        # 5. Status & confidence
        if capture_screen and shot_bytes is None:
            status = "FAILED"
            confidence = 0.0
        elif errors:
            status = "PARTIAL"
            confidence = 0.7
        else:
            status = "OK"
            confidence = 1.0

        return DesktopObservation(
            timestamp=ts,
            capture_status=status,
            monitors=monitors,
            active_monitor_index=target_mon.index if target_mon else None,
            screen_width=target_mon.width if target_mon else 0,
            screen_height=target_mon.height if target_mon else 0,
            dpi_scale=dpi_scale,
            active_window=active_win,
            cursor=cursor_info,
            screenshot_bytes=shot_bytes,
            screenshot_mime=shot_mime,
            raw_screenshot_bytes=raw_png,
            raw_image_width=raw_w,
            raw_image_height=raw_h,
            processed_image_width=proc_w,
            processed_image_height=proc_h,
            regions=regions,
            errors=errors,
            confidence=confidence,
        )
