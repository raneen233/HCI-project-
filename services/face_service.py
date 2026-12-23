"""Face identification + facial expression (Lab 6 / Lab 7 of the course).

  * WHO is it?   face_recognition (dlib) compares the face in the camera with the
                 faces each player enrolled (saved in data/faces.json).
  * HOW do they feel?   DeepFace "emotion" (the same call as the lab notebook).
                 The 7 emotions are grouped into 4 moods the interface can use:
                 happy, upset (angry/sad/fear/disgust), surprised, neutral.

How it fits in (same pattern as gaze_service.py):
  * The webcam is opened ONCE, by gesture_service.
  * Every frame it reads is handed to face_service.submit(frame).
  * This service runs in its OWN thread on the newest frame only, so the hand
    pointer stays smooth. The heavy libraries are imported inside that thread,
    so the game still starts if they are missing (the error is shown in the state).
  * face_service.snapshot() is added to /api/gestures/state as "face".

The server decides who is signed in (see /login/face in app.py): the browser can
only ask, it can never say "I am Farah".
"""
import json
import logging
import os
import threading
import time
from collections import deque
from pathlib import Path

from services.frame_worker import FrameWorker

logger = logging.getLogger(__name__)

DATA = Path(__file__).resolve().parent.parent / "data"
FACES_FILE = DATA / "faces.json"

MATCH_DISTANCE = 0.5       # face_recognition: smaller = stricter (0.6 is the library default)
IDENTITY_VOTES = 3         # the last N identity checks must agree before we trust a name
EMOTION_WINDOW = 4         # a change needs three matching readings in this window
MOOD_TIMEOUT = 2.5         # tolerate a missed analysis, never retain an old mood indefinitely
EMOTION_EVERY = 0.8        # seconds between mood readings
IDENTITY_EVERY = 1.0       # seconds between "who is this?" checks
FACE_TIMEOUT = 2.0         # no reading for this long = no face
ENROLL_SAMPLES = 5         # photos taken when a player enrolls
ENROLL_GAP = 0.6           # seconds between enrollment photos
SMALL = 0.5                # frames are shrunk to half size for dlib (faster)

# DeepFace emotion -> the 4 moods the game uses
MOODS = {"happy": "happy", "surprise": "surprised", "neutral": "neutral",
         "angry": "upset", "sad": "upset", "fear": "upset", "disgust": "upset"}


# ---------------- the two real backends (replaced by fakes in tests) ----------------
class RealBackend:
    """Loads the heavy libraries once, inside the face thread."""

    def __init__(self):
        # DeepFace needs the old Keras that comes with tf-keras
        os.environ.setdefault("TF_USE_LEGACY_KERAS", "1")
        os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")
        os.environ.setdefault("TF_ENABLE_ONEDNN_OPTS", "0")
        import cv2
        import face_recognition
        try:
            from deepface import DeepFace
        except ImportError as exc:
            self.DeepFace = None
            self.emotion_error = str(exc)
            logger.warning("Facial mood analysis is unavailable: %s", exc)
        else:
            self.DeepFace = DeepFace
            self.emotion_error = None
        self.cv2, self.fr = cv2, face_recognition

    def _locate(self, frame):
        small = self.cv2.resize(frame, (0, 0), fx=SMALL, fy=SMALL)
        rgb = self.cv2.cvtColor(small, self.cv2.COLOR_BGR2RGB)
        boxes = self.fr.face_locations(rgb, model="hog")
        return rgb, boxes

    def has_face(self, frame):
        # Detect presence without calculating a 128-number descriptor per face.
        _, boxes = self._locate(frame)
        return bool(boxes)

    def encodings(self, frame):
        rgb, boxes = self._locate(frame)
        return self.fr.face_encodings(rgb, boxes)

    def distances(self, known, encoding):
        return list(self.fr.face_distance(known, encoding))

    def emotion(self, frame):
        """(dominant_emotion, found_face) for the biggest face, or (None, False)."""
        if self.DeepFace is None:
            return None, False
        result = self.DeepFace.analyze(frame, actions=["emotion"], enforce_detection=False,
                                       detector_backend="opencv", silent=True)
        result = result[0] if isinstance(result, list) else result
        box = result.get("region") or {}
        h, w = frame.shape[:2]
        if box.get("w", 0) >= w and box.get("h", 0) >= h:   # no face found: DeepFace used the whole image
            return None, False
        return result["dominant_emotion"], True


# ---------------- the service ----------------
class FaceService:
    def __init__(self, backend_factory=RealBackend, faces_file=FACES_FILE):
        self._factory = backend_factory
        self._file = Path(faces_file)
        self._lock = threading.Lock()
        self._worker = FrameWorker("face-tracker", self._loop)
        self._known = self._load()                 # {"Farah": [[128 numbers], ...], ...}
        self._ids = deque(maxlen=IDENTITY_VOTES)
        self._moods = deque(maxlen=EMOTION_WINDOW)
        self._last_mood_at = 0.0
        self._identify_until = 0.0
        self._enroll = None                        # {"player", "done", "total", "last"} while enrolling
        self._enroll_result = None
        self._state = {
            "available": True, "error": None, "ready": False,
            "emotion_available": False, "emotion_error": None,
            "face": False, "identity": None, "mood": None, "updated": 0.0,
        }

    # ---- storage ----
    def _load(self):
        try:
            return json.loads(self._file.read_text(encoding="utf-8")) if self._file.exists() else {}
        except (OSError, ValueError):
            return {}

    def _save(self):
        self._file.parent.mkdir(parents=True, exist_ok=True)
        self._file.write_text(json.dumps(self._known), encoding="utf-8")

    def enrolled(self):
        with self._lock:
            return sorted(self._known)

    def forget(self, player):
        with self._lock:
            removed = self._known.pop(player, None) is not None
            if removed:
                self._save()
            return removed

    # ---- called by gesture_service for every camera frame ----
    def submit(self, frame):
        self._worker.submit(frame)

    def close(self):
        self._worker.close()

    # ---- enrollment: take a few photos of one player ----
    def start_enroll(self, player):
        with self._lock:
            if self._enroll:
                return False
            self._enroll = {"player": player, "done": 0, "total": ENROLL_SAMPLES, "last": 0.0, "enc": []}
            self._enroll_result = None
            return True

    # ---- background thread ----
    def _loop(self):
        try:
            backend = self._factory()
        except Exception as exc:
            logger.exception("Could not start face recognition")
            with self._lock:
                self._state.update(available=False, error=f"Face recognition failed to start: {exc}")
            return
        with self._lock:
            self._state.update(
                ready=True,
                emotion_available=getattr(backend, "DeepFace", True) is not None,
                emotion_error=getattr(backend, "emotion_error", None),
            )

        last_mood = last_id = 0.0
        for frame in self._worker.frames():
            with self._lock:
                enrolling = self._enroll
            now = time.monotonic()
            try:
                if enrolling:
                    self._enroll_step(backend, frame, now)
                    continue
                # Run the most overdue check first. On a slower laptop an
                # emotion call can take its whole interval and starve Face ID.
                id_due = last_id + IDENTITY_EVERY
                mood_due = last_mood + EMOTION_EVERY
                if now >= id_due and id_due <= mood_due:
                    last_id = now
                    self._identity_step(backend, frame)
                elif now >= mood_due:
                    last_mood = now
                    self._mood_step(backend, frame)
                else:
                    time.sleep(0.03)
            except Exception as exc:               # a bad frame must never kill the thread
                logger.warning("Face frame failed: %s", exc)

    def _mood_step(self, backend, frame):
        if getattr(backend, "DeepFace", True) is None:
            return
        emotion, found = backend.emotion(frame)
        with self._lock:
            now = time.monotonic()
            if now - self._last_mood_at > MOOD_TIMEOUT:
                self._moods.clear()
                self._state["mood"] = None
            if not found:
                return
            self._last_mood_at = now
            mood = MOODS.get(emotion, "neutral")
            self._moods.append(mood)
            # Establish the first mood quickly. Require stronger agreement to
            # switch, so alternating model predictions don't flip the interface.
            required = 3 if self._state["mood"] else 2
            if self._moods.count(mood) >= required:
                self._state["mood"] = mood

    def _identity_step(self, backend, frame):
        with self._lock:
            identify = bool(self._known) and time.monotonic() < self._identify_until
        if not identify and hasattr(backend, "has_face"):
            detected = backend.has_face(frame)
            encodings = []
        else:
            encodings = backend.encodings(frame)
            detected = bool(encodings)
        name = None
        if encodings:
            best = (MATCH_DISTANCE, None)
            for player, known in list(self._known.items()):
                if not known:
                    continue
                d = min(backend.distances(known, encodings[0]))
                if d < best[0]:
                    best = (d, player)
            name = best[1]
        with self._lock:
            if time.time() - self._state["updated"] > FACE_TIMEOUT:
                self._ids.clear()
            self._ids.append(name)
            stable = (len(self._ids) == IDENTITY_VOTES and len(set(self._ids)) == 1)
            self._state.update(
                face=detected,
                identity=name if stable else None,
            )
            if detected:
                self._state["updated"] = time.time()

    def _enroll_step(self, backend, frame, now):
        with self._lock:
            job = self._enroll
        if now - job["last"] < ENROLL_GAP:
            time.sleep(0.03)
            return
        encodings = backend.encodings(frame)
        if len(encodings) != 1:                    # none, or someone else is in the picture
            return
        job["last"] = now
        job["enc"].append([float(x) for x in encodings[0]])
        job["done"] += 1
        if job["done"] >= job["total"]:
            with self._lock:
                self._known[job["player"]] = job["enc"]
                self._save()
                self._enroll = None
                self._enroll_result = {"player": job["player"], "ok": True}
                self._ids.clear()

    # ---- read by /api/gestures/state ----
    def snapshot(self, *, identify=True):
        with self._lock:
            # Gameplay needs presence and emotion only. A sign-in tab (or a
            # legacy API client) keeps matching active even with other tabs open.
            if identify:
                self._identify_until = time.monotonic() + FACE_TIMEOUT
            state = dict(self._state)
            if not identify:
                state["identity"] = None
            if not state["face"] or time.monotonic() - self._last_mood_at > MOOD_TIMEOUT:
                state["mood"] = None
            state["enrolled"] = sorted(self._known)
            enroll = self._enroll
            state["enrolling"] = ({"player": enroll["player"], "done": enroll["done"], "total": enroll["total"]}
                                  if enroll else None)
            state["enroll_result"] = self._enroll_result
        if time.time() - state["updated"] > FACE_TIMEOUT:
            state.update(face=False, mood=None, identity=None)
        state["running"] = self._worker.running()
        return state


face_service = FaceService()
