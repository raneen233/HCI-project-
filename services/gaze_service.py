"""Eye (gaze) tracking with the GazeTracking library.

Library: https://github.com/antoinelame/GazeTracking (MIT licence)
Install it into this project's .venv once (see README):
    pip install -e C:\\Projects\\GazeTracking

How it fits in:
  * The webcam is opened ONCE, by gesture_service (hand tracking).
  * Every frame it reads is handed to gaze_service.submit(frame).
  * Gaze runs in its OWN thread on the newest frame only. dlib is slower than
    MediaPipe, so this keeps the hand pointer smooth.
  * gaze_service.snapshot() is added to /api/gestures/state as "gaze", so the
    browser gets hands + eyes in the same request.

The browser turns the raw ratios into a screen position using each player's
calibration (see /gaze/calibrate).
"""
import logging
import math
import sys
import threading
import time
from collections import deque
from pathlib import Path
from statistics import median

from services.frame_worker import FrameWorker

logger = logging.getLogger(__name__)

# If GazeTracking wasn't pip-installed, look for the cloned folder next to this
# project (e.g. C:\\Projects\\GazeTracking beside C:\\Projects\\HCI-project-).
_SIBLING = Path(__file__).resolve().parents[2] / "GazeTracking"
if _SIBLING.is_dir() and str(_SIBLING) not in sys.path:
    sys.path.append(str(_SIBLING))

try:
    from gaze_tracking import GazeTracking
    IMPORT_ERROR = None
except Exception as exc:  # library or dlib not installed
    GazeTracking = None
    IMPORT_ERROR = (
        "GazeTracking isn't installed in this project's .venv "
        f"({exc.__class__.__name__}: {exc})"
    )

SMOOTHING = 0.5        # weight of each new reading (lower = steadier, slower)
FACE_TIMEOUT = 1.0      # seconds without a reading before we say "no face"
MAX_FPS = 15            # gaze doesn't need more than this


class _GazeFilter:
    """Reject single-frame pupil jumps without carrying an old fixation across a gap."""

    def __init__(self):
        self.samples = deque(maxlen=3)
        self.last = None
        self.h = self.v = None

    def update(self, h, v, now):
        if self.last is None or now - self.last > FACE_TIMEOUT:
            self.samples.clear()
            self.h, self.v = h, v
        self.last = now
        self.samples.append((h, v))
        if len(self.samples) == 3:
            h, v = map(median, zip(*self.samples))
        self.h += (h - self.h) * SMOOTHING
        self.v += (v - self.v) * SMOOTHING
        return self.h, self.v


class GazeService:
    def __init__(self, tracker_factory=None):
        # tracker_factory lets tests use a fake tracker instead of GazeTracking
        self._factory = tracker_factory or GazeTracking
        self._lock = threading.Lock()
        self._worker = FrameWorker("gaze-tracker", self._loop)
        self._state = {
            "available": self._factory is not None,
            "error": None if self._factory is not None else IMPORT_ERROR,
            "face": False,        # are both pupils found?
            "blinking": False,
            "h": None,            # horizontal ratio, smoothed (0..1)
            "v": None,            # vertical ratio, smoothed (0..1)
            "updated": 0.0,       # time of the last good reading
            "fps": 0.0,
        }

    # ---- called by gesture_service for every camera frame ----
    def submit(self, frame):
        if self._factory is None:
            return
        self._worker.submit(frame)

    def close(self):
        self._worker.close()

    # ---- background thread ----
    def _loop(self):
        try:
            tracker = self._factory()
        except Exception as exc:
            logger.exception("Could not start GazeTracking")
            with self._lock:
                self._state.update(available=False, error=f"GazeTracking failed to start: {exc}")
            return

        smoother = _GazeFilter()
        h = v = None
        last = time.monotonic()
        for frame in self._worker.frames():
            try:
                tracker.refresh(frame)
                hr, vr = tracker.horizontal_ratio(), tracker.vertical_ratio()
                blinking = bool(tracker.is_blinking()) if hr is not None else False
            except Exception as exc:
                logger.warning("Gaze frame failed: %s", exc)
                hr = vr = None
                blinking = False

            face = (hr is not None and vr is not None
                    and math.isfinite(hr) and math.isfinite(vr))
            now = time.monotonic()
            # Smooth the jumpy readings; ignore them while blinking (pupils unreliable).
            if face and not blinking:
                h, v = smoother.update(hr, vr, now)

            fps = 1.0 / max(now - last, 1e-3)
            last = now
            with self._lock:
                self._state.update(
                    face=face,
                    blinking=blinking,
                    h=round(h, 4) if (face and h is not None) else None,
                    v=round(v, 4) if (face and v is not None) else None,
                    fps=round(fps, 1),
                )
                if face and not blinking:
                    self._state["updated"] = time.time()

            # don't burn the CPU: cap the rate
            spare = (1.0 / MAX_FPS) - (time.monotonic() - now)
            if spare > 0:
                time.sleep(spare)

    # ---- read by /api/gestures/state ----
    def snapshot(self):
        with self._lock:
            state = dict(self._state)
        if time.time() - state["updated"] > FACE_TIMEOUT:
            state.update(face=False, h=None, v=None)
        state["running"] = self._worker.running()
        return state


gaze_service = GazeService()
