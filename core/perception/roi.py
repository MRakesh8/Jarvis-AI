"""
core/perception/roi.py — Safe Region-of-Interest computation and image cropping.

Preserves surrounding context, clamps safely to monitor/image boundaries,
handles negative multi-monitor coordinates, and supports expandable regions.
"""
from __future__ import annotations

import io
from typing import Optional, Tuple

from core.perception.models import MonitorInfo, RegionOfInterest, WindowInfo


def _clamp_box(
    left: int,
    top: int,
    width: int,
    height: int,
    bounds: MonitorInfo,
) -> Tuple[int, int, int, int]:
    """Clamp a requested box to `bounds` while preserving size where possible."""
    w = max(1, min(int(width), max(1, bounds.width)))
    h = max(1, min(int(height), max(1, bounds.height)))

    l = max(bounds.left, min(int(left), bounds.right - w))
    t = max(bounds.top, min(int(top), bounds.bottom - h))
    return l, t, w, h


def compute_cursor_roi(
    cursor_x: int,
    cursor_y: int,
    bounds: MonitorInfo,
    *,
    width: int = 640,
    height: int = 400,
) -> RegionOfInterest:
    """Compute a context-preserving region centered around the cursor."""
    l, t, w, h = _clamp_box(
        cursor_x - width // 2,
        cursor_y - height // 2,
        width,
        height,
        bounds,
    )
    return RegionOfInterest(
        kind="cursor",
        left=l,
        top=t,
        width=w,
        height=h,
        monitor_index=bounds.index,
    )


def compute_window_roi(
    window: WindowInfo,
    bounds: MonitorInfo,
) -> Optional[RegionOfInterest]:
    """Compute the active-window region intersected with `bounds`."""
    l = max(bounds.left, window.left)
    t = max(bounds.top, window.top)
    r = min(bounds.right, window.right)
    b = min(bounds.bottom, window.bottom)
    w = r - l
    h = b - t
    if w <= 0 or h <= 0:
        return None
    return RegionOfInterest(
        kind="active_window",
        left=l,
        top=t,
        width=w,
        height=h,
        monitor_index=bounds.index,
    )


def expand_roi(
    roi: RegionOfInterest,
    bounds: MonitorInfo,
    *,
    factor: float = 1.5,
) -> RegionOfInterest:
    """Expand an existing ROI around its center when more surrounding context is needed."""
    factor = max(1.1, float(factor))
    cx = roi.left + roi.width // 2
    cy = roi.top + roi.height // 2
    new_w = int(round(roi.width * factor))
    new_h = int(round(roi.height * factor))
    l, t, w, h = _clamp_box(cx - new_w // 2, cy - new_h // 2, new_w, new_h, bounds)
    return RegionOfInterest(
        kind="expanded",
        left=l,
        top=t,
        width=w,
        height=h,
        monitor_index=bounds.index,
    )


def crop_roi_from_image(
    full_img_bytes: bytes,
    roi: RegionOfInterest,
    bounds: MonitorInfo,
    *,
    max_w: int = 1280,
    max_h: int = 720,
    jpeg_quality: int = 85,
) -> RegionOfInterest:
    """Crop `roi` (in global coordinates) from `full_img_bytes` (covering `bounds`)."""
    try:
        import PIL.Image
    except ImportError:
        return roi

    try:
        img = PIL.Image.open(io.BytesIO(full_img_bytes)).convert("RGB")
        img_w, img_h = img.size
        scale_x = img_w / max(1, bounds.width)
        scale_y = img_h / max(1, bounds.height)

        x0 = max(0, min(img_w - 1, int(round((roi.left - bounds.left) * scale_x))))
        y0 = max(0, min(img_h - 1, int(round((roi.top - bounds.top) * scale_y))))
        x1 = max(x0 + 1, min(img_w, int(round((roi.right - bounds.left) * scale_x))))
        y1 = max(y0 + 1, min(img_h, int(round((roi.bottom - bounds.top) * scale_y))))

        cropped = img.crop((x0, y0, x1, y1))
        if cropped.width > max_w or cropped.height > max_h:
            cropped.thumbnail((max_w, max_h), PIL.Image.BILINEAR)
        buf = io.BytesIO()
        cropped.save(buf, format="JPEG", quality=jpeg_quality, optimize=False)
        return RegionOfInterest(
            kind=roi.kind,
            left=roi.left,
            top=roi.top,
            width=roi.width,
            height=roi.height,
            monitor_index=roi.monitor_index,
            image_bytes=buf.getvalue(),
            mime_type="image/jpeg",
        )
    except Exception:
        return roi
