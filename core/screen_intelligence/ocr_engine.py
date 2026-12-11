"""
core/screen_intelligence/ocr_engine.py — Spatial OCR Intelligence.

Preserves bounding boxes, line grouping, paragraph/block grouping,
confidence scores, and UI role hints (heading, button, error, terminal, path).
Supports pluggable OCR backends and custom ocr_fn injection for testing.
"""
from __future__ import annotations

import io
import json
import os
import platform
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from core.lazyimport import installed
from core.screen_intelligence.contracts import OCRBox

_ERROR_RE = re.compile(r"\b(error|exception|traceback|failed|fatal|syntaxerror|typeerror|valueerror)\b", re.I)
_PATH_RE = re.compile(r"([a-zA-Z]:\\[^\s]+|[\w\-]+/[\w\-/\.]+|\.py\b|\.js\b|\.ts\b|\.json\b)")
_STATUS_RE = re.compile(r"\b(running|loading|completed|passed|ok|ready|pending|blocked|idle)\b", re.I)


def preprocess_image(
    img_bytes: bytes,
    roi: Optional[Tuple[int, int, int, int]] = None,
) -> Tuple[bytes, Tuple[int, int]]:
    """Optional crop + grayscale contrast prep using PIL. Returns (bytes, (offset_x, offset_y))."""
    if not installed("PIL"):
        return img_bytes, (0, 0)
    try:
        from PIL import Image, ImageOps

        img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        ox, oy = 0, 0
        if roi is not None:
            rx, ry, rw, rh = roi
            x1 = max(0, int(rx))
            y1 = max(0, int(ry))
            x2 = min(img.width, x1 + max(1, int(rw)))
            y2 = min(img.height, y1 + max(1, int(rh)))
            if x2 > x1 and y2 > y1:
                img = img.crop((x1, y1, x2, y2))
                ox, oy = x1, y1
        gray = ImageOps.autocontrast(img.convert("L"))
        buf = io.BytesIO()
        gray.save(buf, format="PNG")
        return buf.getvalue(), (ox, oy)
    except Exception:
        return img_bytes, (0, 0)


def classify_role_hint(text: str, w: int, h: int) -> str:
    t = text.strip()
    if not t:
        return "text"
    if _ERROR_RE.search(t):
        return "error"
    if _PATH_RE.search(t):
        return "path"
    if _STATUS_RE.search(t) and len(t) <= 32:
        return "status"
    if t.startswith(("$", ">", "PS ", "C:\\", ">>>")) or "[INFO]" in t or "[ERROR]" in t:
        return "terminal"
    if h >= 24 and len(t) <= 60:
        return "heading"
    if len(t) <= 22 and w <= 180 and not any(c in t for c in ".!?;"):
        return "button"
    return "text"


def group_ocr_boxes(boxes: List[OCRBox], line_tol_px: int = 10, para_gap_px: int = 24) -> Tuple[List[OCRBox], List[str]]:
    """Assign line_id and block_id to OCRBoxes and return grouped text lines."""
    if not boxes:
        return [], []

    ordered = sorted(boxes, key=lambda b: (b.y, b.x))
    lines: List[List[OCRBox]] = []
    for box in ordered:
        cy = box.y + box.h / 2.0
        placed = False
        for line in lines:
            ref_cy = sum(b.y + b.h / 2.0 for b in line) / len(line)
            if abs(cy - ref_cy) <= line_tol_px:
                line.append(box)
                placed = True
                break
        if not placed:
            lines.append([box])

    block_id = 0
    prev_bottom: Optional[int] = None
    grouped_boxes: List[OCRBox] = []
    text_lines: List[str] = []

    for line_idx, line in enumerate(lines):
        line.sort(key=lambda b: b.x)
        top = min(b.y for b in line)
        bottom = max(b.bottom for b in line)
        if prev_bottom is not None and (top - prev_bottom) > para_gap_px:
            block_id += 1
        prev_bottom = bottom

        parts = []
        for b in line:
            b.line_id = line_idx
            b.block_id = block_id
            if b.role_hint == "text":
                b.role_hint = classify_role_hint(b.text, b.w, b.h)
            grouped_boxes.append(b)
            parts.append(b.text.strip())
        line_text = " ".join(p for p in parts if p)
        if line_text:
            text_lines.append(line_text)

    return grouped_boxes, text_lines


class OCREngine:
    """Spatial OCR engine with pluggable backend and safe degradation."""

    def __init__(self, ocr_fn: Optional[Callable[[bytes], List[dict]]] = None, *, enable_winrt: bool = True):
        self._ocr_fn = ocr_fn
        self._enable_winrt = enable_winrt

    @staticmethod
    def available_backend(enable_winrt: bool = True) -> str:
        if installed("rapidocr_onnxruntime"):
            return "rapidocr"
        if installed("pytesseract"):
            return "pytesseract"
        if enable_winrt and platform.system().lower() == "windows":
            return "winrt_ocr"
        return "none"

    def extract(
        self,
        img_bytes: Optional[bytes],
        roi: Optional[Tuple[int, int, int, int]] = None,
    ) -> Tuple[List[OCRBox], List[str], str]:
        """Return (ocr_boxes, grouped_lines, backend_used)."""
        if not img_bytes:
            return [], [], "none"

        proc_bytes, (ox, oy) = preprocess_image(img_bytes, roi=roi)
        raw_items: List[dict] = []
        backend = "none"

        if self._ocr_fn is not None:
            backend = "custom"
            try:
                raw_items = list(self._ocr_fn(proc_bytes) or [])
            except Exception:
                raw_items = []
                backend = "error"
        elif installed("rapidocr_onnxruntime"):
            backend = "rapidocr"
            raw_items = self._run_rapidocr(proc_bytes)
        elif installed("pytesseract"):
            backend = "pytesseract"
            raw_items = self._run_pytesseract(proc_bytes)
        elif self._enable_winrt and platform.system().lower() == "windows":
            backend = "winrt_ocr"
            raw_items = self._run_winrt_ocr(proc_bytes)

        boxes: List[OCRBox] = []
        for item in raw_items:
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            boxes.append(
                OCRBox(
                    text=text,
                    x=int(item.get("x", 0)) + ox,
                    y=int(item.get("y", 0)) + oy,
                    w=max(1, int(item.get("w", 1))),
                    h=max(1, int(item.get("h", 1))),
                    confidence=float(item.get("confidence", 0.0)),
                    role_hint=str(item.get("role_hint") or "text"),
                )
            )

        grouped, lines = group_ocr_boxes(boxes)
        return grouped, lines, backend

    @staticmethod
    def _run_rapidocr(img_bytes: bytes) -> List[dict]:
        try:
            from rapidocr_onnxruntime import RapidOCR

            reader = RapidOCR()
            res, _ = reader(img_bytes)
            out: List[dict] = []
            for entry in res or []:
                quad, text, score = entry[0], entry[1], entry[2]
                xs = [p[0] for p in quad]
                ys = [p[1] for p in quad]
                x, y = int(min(xs)), int(min(ys))
                w, h = int(max(xs) - x), int(max(ys) - y)
                out.append({"text": text, "x": x, "y": y, "w": w, "h": h, "confidence": float(score)})
            return out
        except Exception:
            return []

    @staticmethod
    def _run_winrt_ocr(img_bytes: bytes) -> List[dict]:
        """Offline Windows 10/11 built-in OCR via Windows.Media.Ocr (no pip deps)."""
        tmp_path: Optional[Path] = None
        try:
            fd, raw = tempfile.mkstemp(prefix="jarvis_ocr_", suffix=".png")
            os.close(fd)
            tmp_path = Path(raw)
            tmp_path.write_bytes(img_bytes)

            ps_script = (
                "$ErrorActionPreference='Stop';"
                "Add-Type -AssemblyName System.Runtime.WindowsRuntime;"
                "$null=[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime];"
                "$null=[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime];"
                "$null=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime];"
                "function Await($op,$t){"
                "$m=[System.WindowsRuntimeSystemExtensions].GetMethods()|?{$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.IsGenericMethod}|select -First 1;"
                "$task=$m.MakeGenericMethod($t).Invoke($null,@($op));$task.Wait();return $task.Result};"
                f"$file=Await([Windows.Storage.StorageFile]::GetFileFromPathAsync('{str(tmp_path)}'))([Windows.Storage.StorageFile]);"
                "$stream=Await($file.OpenAsync([Windows.Storage.FileAccessMode]::Read))([Windows.Storage.Streams.IRandomAccessStream]);"
                "$dec=Await([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream))([Windows.Graphics.Imaging.BitmapDecoder]);"
                "$bmp=Await($dec.GetSoftwareBitmapAsync())([Windows.Graphics.Imaging.SoftwareBitmap]);"
                "$ocr=[Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages();"
                "$res=Await($ocr.RecognizeAsync($bmp))([Windows.Media.Ocr.OcrResult]);"
                "$items=@();"
                "foreach($line in $res.Lines){foreach($w in $line.Words){"
                "$r=$w.BoundingRect;$items+=@{text=$w.Text;x=[int]$r.X;y=[int]$r.Y;w=[int]$r.Width;h=[int]$r.Height;confidence=0.85}"
                "}};"
                "$items|ConvertTo-Json -Compress"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_script],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return []
            data = json.loads(proc.stdout.strip())
            if isinstance(data, dict):
                return [data]
            return data if isinstance(data, list) else []
        except Exception:
            return []
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    @staticmethod
    def _run_pytesseract(img_bytes: bytes) -> List[dict]:
        try:
            import pytesseract
            from PIL import Image

            img = Image.open(io.BytesIO(img_bytes))
            data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
            out: List[dict] = []
            n = len(data.get("text", []))
            for i in range(n):
                txt = str(data["text"][i] or "").strip()
                if not txt:
                    continue
                conf = float(data["conf"][i])
                out.append({
                    "text": txt,
                    "x": int(data["left"][i]),
                    "y": int(data["top"][i]),
                    "w": int(data["width"][i]),
                    "h": int(data["height"][i]),
                    "confidence": max(0.0, conf / 100.0),
                })
            return out
        except Exception:
            return []

    @staticmethod
    def _run_winrt_ocr(img_bytes: bytes) -> List[dict]:
        """Offline Windows 10/11 built-in OCR via Windows.Media.Ocr (no pip deps)."""
        tmp_path: Optional[Path] = None
        try:
            fd, raw = tempfile.mkstemp(prefix="jarvis_ocr_", suffix=".png")
            os.close(fd)
            tmp_path = Path(raw)
            tmp_path.write_bytes(img_bytes)

            ps_script = (
                "$ErrorActionPreference='Stop';"
                "Add-Type -AssemblyName System.Runtime.WindowsRuntime;"
                "$null=[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime];"
                "$null=[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime];"
                "$null=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime];"
                "function Await($op,$t){"
                "$m=[System.WindowsRuntimeSystemExtensions].GetMethods()|?{$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.IsGenericMethod}|select -First 1;"
                "$task=$m.MakeGenericMethod($t).Invoke($null,@($op));$task.Wait();return $task.Result};"
                f"$file=Await([Windows.Storage.StorageFile]::GetFileFromPathAsync('{str(tmp_path)}'))([Windows.Storage.StorageFile]);"
                "$stream=Await($file.OpenAsync([Windows.Storage.FileAccessMode]::Read))([Windows.Storage.Streams.IRandomAccessStream]);"
                "$dec=Await([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream))([Windows.Graphics.Imaging.BitmapDecoder]);"
                "$bmp=Await($dec.GetSoftwareBitmapAsync())([Windows.Graphics.Imaging.SoftwareBitmap]);"
                "$ocr=[Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages();"
                "$res=Await($ocr.RecognizeAsync($bmp))([Windows.Media.Ocr.OcrResult]);"
                "$items=@();"
                "foreach($line in $res.Lines){foreach($w in $line.Words){"
                "$r=$w.BoundingRect;$items+=@{text=$w.Text;x=[int]$r.X;y=[int]$r.Y;w=[int]$r.Width;h=[int]$r.Height;confidence=0.85}"
                "}};"
                "$items|ConvertTo-Json -Compress"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_script],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return []
            data = json.loads(proc.stdout.strip())
            if isinstance(data, dict):
                return [data]
            return data if isinstance(data, list) else []
        except Exception:
            return []
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
