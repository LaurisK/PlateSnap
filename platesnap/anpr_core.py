#!/usr/bin/env python3
"""anpr_core — event-driven license-plate reader.

Given a camera RTSP URL, grab the highest-res still and read a plate off it, retrying
up to N times. Recognition runs **only on a grabbed still**, never on the live stream —
something upstream (e.g. Frigate) says "a vehicle appeared"; this does the OCR on demand.

Uses `fast-alpr` = a yolov9 plate DETECTOR + `cct-xs` OCR recognizer (the recognizer
alone returns garbage on a loose crop — the detector stage is what makes it work).

IMPORTANT — crop before detect. The detector downsamples its whole input to 384 px, so on
a full 2304-wide frame a ~65 px plate shrinks to ~11 px and is missed. Pass a `roi`
(fractions of the frame) covering the area where vehicles/plates actually appear so the
plate stays large enough. With no roi the full frame is used, which only works for plates
that are already large in frame.

Shared by the local CLI test and the add-on worker (`run.py`).
"""
from __future__ import annotations
import time
import cv2
import numpy as np

DETECTOR_MODEL = "yolo-v9-t-384-license-plate-end2end"
OCR_MODEL = "cct-xs-v1-global-model"

_ALPR = None


def get_alpr():
    """Lazy singleton — loading the ONNX models takes ~1 s."""
    global _ALPR
    if _ALPR is None:
        from fast_alpr import ALPR
        _ALPR = ALPR(detector_model=DETECTOR_MODEL, ocr_model=OCR_MODEL)
    return _ALPR


def parse_roi(spec):
    """Parse an "x0,y0,x1,y1" fractions string into a tuple, or None for full frame."""
    if not spec:
        return None
    try:
        x0, y0, x1, y1 = (float(v) for v in str(spec).split(","))
        return (x0, y0, x1, y1)
    except Exception:
        return None


def _conf(c):
    """fast-alpr OCR confidence is a per-character list; collapse to one score."""
    if isinstance(c, (list, tuple, np.ndarray)):
        return float(np.mean(c)) if len(c) else 0.0
    return float(c or 0.0)


def _crop(frame, roi):
    if not roi:
        return frame
    h, w = frame.shape[:2]
    x0, y0, x1, y1 = roi
    return frame[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)]


def recognize(frame_bgr, roi=None, min_ocr_conf=0.55):
    """Detect+OCR on (a crop of) a frame. Returns best (text, ocr_conf, det_conf) or None.
    'Best' = highest OCR confidence among detected plates that clear min_ocr_conf."""
    if frame_bgr is None:
        return None
    crop = _crop(frame_bgr, roi)
    best = None
    for r in get_alpr().predict(crop):
        ocr = getattr(r, "ocr", None)
        text = (getattr(ocr, "text", None) or "").strip() if ocr else ""
        oconf = _conf(getattr(ocr, "confidence", 0.0)) if ocr else 0.0
        det = getattr(r, "detection", None)
        dconf = float(getattr(det, "confidence", 0.0) or 0.0) if det else 0.0
        if not text or oconf < min_ocr_conf:
            continue
        if best is None or oconf > best[1]:
            best = (text, oconf, dconf)
    return best


def _open(url, open_timeout_s=8):
    cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
    cap.set(cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, int(open_timeout_s * 1000))
    cap.set(cv2.CAP_PROP_READ_TIMEOUT_MSEC, int(open_timeout_s * 1000))
    return cap if cap.isOpened() else None


def grab_frame(url, warm=6):
    """Open, read a few frames (past the keyframe/buffer warm-up), return a BGR frame."""
    cap = _open(url)
    if cap is None:
        return None
    try:
        frame = None
        for _ in range(warm):
            ok, f = cap.read()
            if ok and f is not None:
                frame = f
        return frame
    finally:
        cap.release()


def read_plate(url, attempts=5, roi=None, min_ocr_conf=0.55, gap_s=0.6, log=print):
    """Grab a fresh still and try to read a plate, up to `attempts` times.

    Returns: {recognized, plate, ocr_conf, det_conf, attempts_used}. One RTSP
    connection is reused across attempts; each attempt reads a fresh frame so a vehicle
    that was mid-move / momentarily obscured gets another chance on a newer frame.
    """
    cap = _open(url)
    used = 0
    try:
        for i in range(1, attempts + 1):
            used = i
            frame = None
            if cap is not None:
                for _ in range(4):                # advance to a fresh frame
                    ok, f = cap.read()
                    if ok and f is not None:
                        frame = f
            if frame is None:                     # connection dropped — reopen once
                if cap is not None:
                    cap.release()
                cap = _open(url)
                frame = grab_frame(url) if cap is None else None
            if frame is None:
                log(f"  attempt {i}/{attempts}: grab failed")
                time.sleep(gap_s)
                continue
            h, w = frame.shape[:2]
            best = recognize(frame, roi=roi, min_ocr_conf=min_ocr_conf)
            if best:
                text, oconf, dconf = best
                log(f"  attempt {i}/{attempts}: {w}x{h} -> '{text}' ocr={oconf:.2f} det={dconf:.2f}")
                return {"recognized": True, "plate": text, "ocr_conf": round(oconf, 3),
                        "det_conf": round(dconf, 3), "attempts_used": i}
            log(f"  attempt {i}/{attempts}: {w}x{h} -> no plate")
            if i < attempts:
                time.sleep(gap_s)
        return {"recognized": False, "plate": None, "ocr_conf": 0.0,
                "det_conf": 0.0, "attempts_used": used}
    finally:
        if cap is not None:
            cap.release()


if __name__ == "__main__":
    import sys, json
    if len(sys.argv) < 2:
        print("usage: anpr_core.py <rtsp_url> [attempts] [roi x0,y0,x1,y1]")
        raise SystemExit(2)
    url = sys.argv[1]
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 5
    roi = parse_roi(sys.argv[3]) if len(sys.argv) > 3 else None
    print(f"reading plate from {url} (up to {n} attempts, roi={roi})...")
    t0 = time.time()
    res = read_plate(url, attempts=n, roi=roi)
    res["seconds"] = round(time.time() - t0, 1)
    print(json.dumps(res, indent=2))
