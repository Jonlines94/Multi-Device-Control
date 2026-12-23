"""READ WHAT A TV IS SHOWING (0.28.0) - for the sign-in check.

A still is taken from the TV (Google TV: over its screen-view ADB link; Apple TV: the screen view's newest picture, or
one still through the screen bridge) and its text is read offline - nothing is sent anywhere:
    Mac      Apple's own text recognition (Vision framework, part of macOS; works on Intel and Apple silicon)
    Windows  RapidOCR (Apache-2.0, ONNX models shipped inside the package)
(onnxruntime has no Intel-Mac build, so the Mac uses the system's recogniser instead.) Many TV apps draw their own screens (Netflix,
YouTube), so recognising the picture works where Android's screen dump sees an empty canvas.

What is read is used to decide one thing (signed in / signed out / a code to enter) and is never logged or saved;
only the decision, the code and the activation address are kept.
"""
from __future__ import annotations

import logging
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger("atvfc.screen_read")
_engine = None
_engine_lock = threading.Lock()
_run_lock = threading.Lock()          # one recognition at a time: it already uses every core


class ReadError(Exception):
    pass


@dataclass
class Word:
    text: str
    conf: float
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def h(self) -> float:
        return self.y1 - self.y0


def engine_name() -> str:
    return "vision" if sys.platform == "darwin" else "rapidocr"


def available() -> Tuple[bool, str]:
    """Is a reader installed? Cheap: looks for the packages without loading them (loading takes seconds)."""
    import importlib.util
    need = ("Vision", "Foundation") if engine_name() == "vision" else ("rapidocr_onnxruntime", "cv2", "onnxruntime")
    try:
        missing = [m for m in need if importlib.util.find_spec(m) is None]
    except Exception as exc:  # noqa: BLE001
        return False, f"TEXT RECOGNITION IS NOT IN THIS INSTALL ({type(exc).__name__})"
    if missing:
        return False, f"TEXT RECOGNITION IS NOT IN THIS INSTALL (missing {', '.join(missing)})"
    return True, ""


def _vision_words(image: bytes) -> List[Word]:
    """macOS: VNRecognizeTextRequest (accurate level, language correction off so codes stay as shown)."""
    import Foundation
    import Vision
    data = Foundation.NSData.dataWithBytes_length_(image, len(image))
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    req.setUsesLanguageCorrection_(False)
    handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(data, None)
    ok, err = handler.performRequests_error_([req], None)
    if not ok:
        raise ReadError("THE TV PICTURE COULD NOT BE READ")
    out = []
    W, H = 1280.0, 720.0                       # Vision boxes are 0..1 with the origin bottom-left: scale to a 16:9 page
    for obs in req.results() or []:
        cand = obs.topCandidates_(1)
        if not cand:
            continue
        c = cand[0]
        (x, y), (w, h) = obs.boundingBox()
        out.append(Word(str(c.string()).strip(), float(c.confidence()), x * W, (1 - y - h) * H, (x + w) * W, (1 - y) * H))
    return out


def _get_engine():
    global _engine
    with _engine_lock:
        if _engine is None:
            from rapidocr_onnxruntime import RapidOCR
            _engine = RapidOCR()
        return _engine


def read_words(image: bytes) -> List[Word]:
    """Every piece of text on the picture, top to bottom, left to right."""
    ok, why = available()
    if not ok:
        raise ReadError(why)
    if engine_name() == "vision":
        with _run_lock:
            out = _vision_words(image)
        out.sort(key=lambda wd: (round(wd.y0 / 12), wd.x0))
        return [wd for wd in out if wd.text]
    import cv2
    import numpy as np
    img = cv2.imdecode(np.frombuffer(image, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ReadError("THE TV PICTURE COULD NOT BE OPENED")
    h, w = img.shape[:2]
    if w > 1600:                                   # 4K stills: recognition is as good at 1280 and much quicker
        s = 1280 / w
        img = cv2.resize(img, (1280, int(h * s)), interpolation=cv2.INTER_AREA)
    with _run_lock:
        res, _ = _get_engine()(img)
    out = []
    for box, text, conf in res or []:
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        out.append(Word(str(text).strip(), float(conf), min(xs), min(ys), max(xs), max(ys)))
    out.sort(key=lambda wd: (round(wd.y0 / 12), wd.x0))
    return [wd for wd in out if wd.text]


def lines_of(words: List[Word]) -> List[str]:
    """Words on the same line joined left to right (a code shown as '8471 2093' comes back as one line)."""
    lines: List[List[Word]] = []
    for wd in sorted(words, key=lambda x: ((x.y0 + x.y1) / 2, x.x0)):
        mid = (wd.y0 + wd.y1) / 2
        for ln in lines:
            ref = ln[0]
            if abs(mid - (ref.y0 + ref.y1) / 2) < max(ref.h, wd.h) * 0.5:
                ln.append(wd)
                break
        else:
            lines.append([wd])
    return [" ".join(x.text for x in sorted(ln, key=lambda x: x.x0)) for ln in lines]


def grab_still(device: Dict[str, Any], timeout: float = 25.0) -> bytes:
    """One picture of what the TV shows now, for reading."""
    provider = device.get("provider")
    if provider == "ANDROID_TV":
        from app.services import google_adb
        ok, why = google_adb.ready(device)
        if not ok:
            raise ReadError(why)
        try:
            return google_adb.snap(device, 1280)
        except google_adb.AdbError as exc:
            raise ReadError(str(exc)) from None
    # Apple TV: the screen view's newest picture if it is fresh, else one still through the bridge
    from app.services import atv_bridge
    from app.services import screen_source as ss
    try:
        src = ss.manager._sources.get(int(device["id"]))      # only a source that is already running
        fr = src.latest_frame() if src is not None else None
        if fr is not None and time.time() - float(getattr(fr, "ts", 0) or 0) < 2.0:
            return fr.data
    except Exception:  # noqa: BLE001
        pass
    if not (atv_bridge.device_pairing(int(device["id"])) or {}).get("record"):
        raise ReadError("PAIR THIS APPLE TV FOR SCREEN VIEW (SCREEN SETUP) SO ITS SCREEN CAN BE READ")
    got: Dict[str, bytes] = {}
    stop = threading.Event()

    def publish(b: bytes) -> None:
        got["jpg"] = b
        stop.set()
    end = time.monotonic() + timeout
    try:
        atv_bridge.run_snap(device, publish, stop, lambda: time.monotonic() < end, interval=1, width=1280)
    except atv_bridge.BridgeError as exc:
        if "jpg" not in got:
            raise ReadError(str(exc)) from None
    if "jpg" not in got:
        raise ReadError("THE APPLE TV DID NOT SEND A PICTURE IN TIME")
    return got["jpg"]


def read_screen(device: Dict[str, Any]) -> Dict[str, Any]:
    """{lines, words} of what the TV shows now. The text stays in memory for the caller; nothing is logged."""
    img = grab_still(device)
    words = read_words(img)
    return {"lines": lines_of(words), "words": words}
