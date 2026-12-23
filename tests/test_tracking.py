"""Camera-independent checks for recognition, streaming and temporal filters."""
import copy
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from dollarpy import Recognizer

import app as skribble
from services.face_service import FaceService, IDENTITY_VOTES, MOOD_TIMEOUT
from services.frame_worker import FrameWorker
from services.gaze_service import _GazeFilter
from services.gesture_classifier import GestureClassifier, GESTURE_LABELS
from services.gesture_service import DATASET_PATH, GestureService


class FrameWorkerTests(unittest.TestCase):
    def test_slow_tracker_only_sees_latest_frame_and_shuts_down(self):
        busy = threading.Event()
        release = threading.Event()
        caught_up = threading.Event()
        seen = []

        def track():
            for frame in worker.frames():
                seen.append(frame)
                if frame == 1:
                    busy.set()
                    release.wait(timeout=3)
                if frame == 3:
                    caught_up.set()

        worker = FrameWorker("test-camera", track)
        self.addCleanup(worker.close)
        worker.submit(1)
        self.assertTrue(busy.wait(timeout=2))
        worker.submit(2)
        worker.submit(3)
        release.set()
        self.assertTrue(caught_up.wait(timeout=2))
        worker.close()
        self.assertFalse(worker.running())
        self.assertEqual(seen, [1, 3])


class GestureTests(unittest.TestCase):
    def test_matches_fresh_dollarpy_without_growing_templates(self):
        classifier = GestureClassifier(DATASET_PATH)
        samples = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
        templates = classifier._recognizer.templates
        for gesture in ("pinch", "open_palm", "fist"):
            for side in ("Left", "Right"):
                with self.subTest(gesture=gesture, side=side):
                    hand = samples[gesture][1]
                    if side == "Left":
                        hand = [[-x, y] for x, y in hand]
                    points = classifier.normalize_landmarks(hand, side)
                    # The library mutates its templates, so give each reference
                    # call a fresh copy just like the first frame of a session.
                    reference = Recognizer(copy.deepcopy(templates))
                    name, expected = reference.recognize(classifier._to_points(points))
                    label, score = classifier.recognize(hand, side)
                    self.assertEqual(label, GESTURE_LABELS.get(name, name))
                    self.assertAlmostEqual(score, expected, places=10)
        self.assertTrue(all(len(t) == 21 for t in templates))

    def test_stream_skips_obsolete_frames_and_exits_on_stop(self):
        camera = GestureService()
        camera._state.update(running=True, sequence=1)
        stream = camera.state_stream(identify=False)
        self.assertEqual(next(stream)["sequence"], 1)
        camera._state.update(sequence=4)
        self.assertEqual(next(stream)["sequence"], 4)
        camera.stop()
        self.assertFalse(next(stream)["running"])
        self.assertRaises(StopIteration, next, stream)

    def test_event_and_polling_routes_use_same_state(self):
        camera = GestureService()
        with patch.object(skribble, "gesture_service", camera), patch.object(skribble.tool_service, "want") as want:
            client = skribble.app.test_client()
            state = client.get("/api/gestures/state?identity=0").get_json()
            events = client.get("/api/gestures/events?identity=0")
            self.assertEqual(events.mimetype, "text/event-stream")
            self.assertTrue(events.data.endswith(b"\n\n"))
            self.assertEqual(json.loads(events.data.removeprefix(b"data: ")), state)
            want.assert_not_called()

    def test_drawing_keeps_tool_detection_active_on_stream_and_polling(self):
        camera = GestureService()
        camera._state.update(running=True, sequence=1)
        client = skribble.app.test_client()
        with (
            patch.object(skribble, "gesture_service", camera),
            patch.object(skribble.tool_service, "want") as want,
            patch.object(skribble.tool_service, "snapshot", return_value={"active": "pen"}),
            patch.object(skribble.face_service, "snapshot", return_value={}) as face,
        ):
            with client.get("/api/gestures/events?identity=0&tools=1") as response:
                stream = iter(response.response)
                for sequence in (1, 2):
                    camera._state.update(sequence=sequence)
                    state = json.loads(next(stream).removeprefix(b"data: "))
                    self.assertEqual(state["sequence"], sequence)
                    self.assertEqual(state["tool"]["active"], "pen")
                    self.assertEqual(want.call_count, sequence)
                    face.assert_called_with(identify=False)

            poll = client.get("/api/gestures/state?identity=0&tools=1")
            self.assertEqual(poll.get_json(), state)
            self.assertEqual(want.call_count, 3)
            face.assert_called_with(identify=False)


class GazeTests(unittest.TestCase):
    def test_filters_spikes_but_follows_a_new_fixation_and_resets_after_loss(self):
        gaze = _GazeFilter()
        gaze.update(0.5, 0.5, 0)
        gaze.update(0.5, 0.5, 0.1)
        self.assertEqual(gaze.update(0.1, 0.9, 0.2), (0.5, 0.5))
        self.assertEqual(gaze.update(0.5, 0.5, 0.3), (0.5, 0.5))
        for i in range(6):
            h, v = gaze.update(0.2, 0.8, 0.4 + i / 10)
        self.assertAlmostEqual(h, 0.2, delta=0.01)
        self.assertAlmostEqual(v, 0.8, delta=0.01)
        self.assertEqual(gaze.update(0.7, 0.3, 2.5), (0.7, 0.3))


class FaceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.face = FaceService(faces_file=Path(folder.name) / "faces.json")
        self.backend = Mock()
        self.backend.has_face.return_value = True
        self.backend.encodings.return_value = [[1.0]]
        self.backend.distances.return_value = [0.1]

    def test_mood_needs_agreement_and_expires(self):
        self.face._identity_step(self.backend, None)

        def read(emotion):
            self.backend.emotion.return_value = emotion, emotion is not None
            self.face._mood_step(self.backend, None)
            return self.face.snapshot()["mood"]

        self.assertIsNone(read("happy"))
        self.assertEqual(read("happy"), "happy")
        for label in ["sad", "happy", None, "angry", "happy", "sad"]:
            self.assertEqual(read(label), "happy")
        self.assertEqual(read("fear"), "upset")
        with patch("services.face_service.time.monotonic", return_value=time.monotonic() + MOOD_TIMEOUT + 1):
            self.assertIsNone(self.face.snapshot()["mood"])
            self.assertIsNone(read("neutral"))

    def test_presence_only_does_not_skip_login_checks_or_retain_identity_on_loss(self):
        self.face._known = {"Player": [[1.0]]}
        self.face.snapshot(identify=False)
        self.face._identity_step(self.backend, None)
        self.backend.encodings.assert_not_called()
        self.assertTrue(self.face.snapshot()["face"])  # sign-in client joins
        for _ in range(IDENTITY_VOTES - 1):
            self.face._identity_step(self.backend, None)
            self.assertIsNone(self.face.snapshot()["identity"])
        self.face._identity_step(self.backend, None)
        self.assertIsNone(self.face.snapshot(identify=False)["identity"])
        self.assertEqual(self.face.snapshot()["identity"], "Player")
        self.backend.encodings.return_value = []
        self.face._identity_step(self.backend, None)
        self.assertIsNone(self.face.snapshot()["identity"])
        self.assertFalse(self.face.snapshot()["face"])

    def test_enrollment_still_requires_a_single_face_and_all_samples(self):
        self.assertTrue(self.face.start_enroll("Player"))
        self.backend.encodings.return_value = [[1], [2]]
        self.face._enroll_step(self.backend, None, 1)
        job = self.face.snapshot(identify=False)["enrolling"]
        self.assertEqual(job["done"], 0)
        self.backend.encodings.return_value = [[1]]
        for i in range(job["total"]):
            self.face._enroll_step(self.backend, None, i + 2)
        self.assertEqual(self.face.enrolled(), ["Player"])
        self.assertTrue(self.face.forget("Player"))
        self.assertFalse(self.face.enrolled())
