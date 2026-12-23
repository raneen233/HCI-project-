import json
import math
import random
from pathlib import Path
from typing import Sequence

import numpy as np
from dollarpy import Point, Recognizer, Template


GESTURES = ("pinch", "open_palm", "fist")
GESTURE_LABELS = {"fist": "giza"}
FINGER_STROKES = {
    0: (0,),
    1: (1, 2, 3, 4),
    2: (5, 6, 7, 8),
    3: (9, 10, 11, 12),
    4: (13, 14, 15, 16),
    5: (17, 18, 19, 20),
}


class _CloudMatcher(Recognizer):
    """DollarPy's 32-point match, batched across templates and alignments."""

    N = 32

    def __init__(self, templates):
        super().__init__(templates)
        # DollarPy resamples by inserting points into its input. Work on copies
        # and normalize each saved hand exactly once, even across camera restarts.
        self.clouds = np.array([self._cloud(t) for t in templates])
        self.starts = np.arange(0, self.N, math.isqrt(self.N))

    def _cloud(self, points):
        return [(p.x, p.y) for p in self._normalize(list(points), self.N)]

    def recognize(self, points):
        hand = np.asarray(self._cloud(points))
        # Compute each pairwise distance once. Transposing gives the reverse
        # direction of the same greedy match, with its own used-point mask.
        delta = self.clouds[:, None, :, :] - hand[None, :, None, :]
        distances = np.hypot(delta[..., 0], delta[..., 1])
        both = np.concatenate((distances, distances.transpose(0, 2, 1)))
        rows = np.arange(len(both))[:, None]
        totals = np.zeros((len(both), len(self.starts)))
        columns = np.arange(len(self.starts))
        penalty = np.zeros((*totals.shape, self.N))
        for offset in range(self.N):
            costs = both[rows, (self.starts + offset) % self.N]
            costs += penalty  # matched points cannot be reused
            nearest = costs.argmin(axis=2)
            indices = (rows, columns, nearest)
            totals += (1 - offset / self.N) * costs[indices]
            penalty[indices] = np.inf

        best = totals.reshape(2, len(self.templates), -1).min(axis=(0, 2))
        winner = best.argmin()
        score = max(1 - float(best[winner]) / 2, 0.0)
        return (self.templates[winner].name if score else None), score


class GestureClassifier:
    def __init__(self, dataset_path: Path) -> None:
        data = json.loads(dataset_path.read_text(encoding="utf-8"))
        templates = []
        randomizer = random.Random(42)

        for gesture in GESTURES:
            samples = data.get(gesture, [])[:]
            if not samples:
                raise ValueError(f"No training samples found for {gesture}.")
            randomizer.shuffle(samples)
            selected = samples[30:40] or samples[:10]
            templates.extend(
                Template(gesture, self._to_points(sample))
                for sample in selected
            )

        self._recognizer = _CloudMatcher(templates)

    @staticmethod
    def _to_points(points: Sequence[Sequence[float]]) -> list[Point]:
        return [
            Point(float(points[index][0]), float(points[index][1]), stroke_id + 1)
            for stroke_id, indices in FINGER_STROKES.items()
            for index in indices
        ]

    @staticmethod
    def normalize_landmarks(
        landmarks: Sequence[Sequence[float]], handedness: str
    ) -> list[list[float]]:
        if len(landmarks) != 21:
            raise ValueError("Expected exactly 21 hand landmarks.")

        points = []
        for point in landmarks:
            if len(point) < 2:
                raise ValueError("Each landmark must contain x and y coordinates.")
            x, y = float(point[0]), float(point[1])
            if not math.isfinite(x) or not math.isfinite(y):
                raise ValueError("Landmark coordinates must be finite numbers.")
            points.append([x, y])

        wrist_x, wrist_y = points[0]
        points = [[x - wrist_x, y - wrist_y] for x, y in points]
        scale = math.hypot(*points[9])
        if scale <= 1e-6:
            raise ValueError("Hand landmarks have no measurable scale.")

        for point in points:
            point[0] /= scale
            point[1] /= scale
            if handedness == "Left":
                point[0] *= -1
        return points

    def recognize(
        self, landmarks: Sequence[Sequence[float]], handedness: str
    ) -> tuple[str, float]:
        points = self.normalize_landmarks(landmarks, handedness)
        gesture, score = self._recognizer.recognize(self._to_points(points))
        return GESTURE_LABELS.get(gesture, gesture), float(score)
