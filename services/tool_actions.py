"""Draw with the real pen / pencil / eraser, and recognize its movements with DollarPy.

tool_service (YOLO) says which tools are in the picture and where. ToolTracker follows
the one in the player's hand:
  * tilted, like writing -> draws at the estimated tip
  * upright              -> only moves the cursor
  * upright + a movement -> DollarPy names it: side_to_side, circle or up_down

Waving the tool (there, back, there again) counts right away, wherever it starts or ends.
Other movements count once the tool is held still. Simply moving to another place never
counts (DollarPy ignores direction, so the code checks that the tool also came back).
"""
import math
from collections import deque
from statistics import mean, median

from dollarpy import Point, Recognizer, Template

FRAME_ASPECT = 640 / 480
# This part of the camera picture is stretched over the canvas: (left, top, right, bottom)
DRAW_AREA = (0.15, 0.35, 0.85, 0.95)

# --- which box is the player's tool ---
START_CONFIDENCE = 0.35
MAX_START_WIDTH = 0.2       # a tool is picked up from an upright, narrow box...
MAX_START_LEAN = 0.35       # ...because wide boxes were mostly background mistakes
IN_HAND_CONFIDENCE = 0.25   # less is enough, at any tilt, when MediaPipe sees the fingers on it
SURE_CONFIDENCE = 0.7       # enough to show a tool even if the hand can't be seen
HAND_MARGIN = 0.08          # how far outside the box the fingertips may be
MAX_JUMP = 0.25             # farther than this from the last position is another object
LOST_SECONDS = 1.0
LINE_GAP_SECONDS = 0.4      # a shorter dropout doesn't break the line
DECIDE_SECONDS = 0.6        # watch this long before deciding pen / pencil / eraser...
DECIDE_LEAD = 1.4           # ...if one clearly leads,
DECIDE_LATEST = 1.5         # and at the latest now

# --- tilt: box width / height, in real proportions (0 = upright, 1 = 45 degrees) ---
DRAW_LEAN = 0.6
LIFT_LEAN = 0.45
MIN_TILT_SIZE = 0.25        # smaller boxes show only part of the tool
CUT_OFF = 0.98              # a big box ending below this: the tip is outside the picture
TOO_CLOSE_SIZE = 0.5
TIP_SMOOTHING = (0.2, 0.85)  # follow slow changes gently (shaking) and fast ones closely
PARTIAL_SHRINK = 0.8        # a box suddenly this much shorter shows only part of the tool...
PARTIAL_SECONDS = 2.5       # ...unless it stays that way

# --- movements (distances in camera heights) ---
STILL_SECONDS = 0.4         # hold still this long to get ready...
END_SECONDS = 0.7           # ...and this long to finish; turning around is a shorter pause
STILL_RANGE = 0.05
MOVE_START = 0.07
MIN_SIZE = 0.12
MAX_SECONDS = 6.0
WAVE_SECONDS = 3.0
ACTION_PAUSE = 1.5          # so one long wave is not two actions
WAVE_SWINGS = 3             # there, back, there
SWING_SIZE = 0.09           # each at least this long
MIN_SCORE = 0.4             # in tests, sloppy real movements scored about 0.4-0.7


# ---------------- DollarPy ----------------
def _line(degrees, length=1.0, points=17):
    a = math.radians(degrees)
    there = [(math.cos(a) * length * i / (points - 1), math.sin(a) * length * i / (points - 1))
             for i in range(points)]
    return there + there[-2::-1]                      # and back again


def _ellipse(width, height, points=33):
    return [(width / 2 * math.cos(2 * math.pi * i / (points - 1)),
             height / 2 * math.sin(2 * math.pi * i / (points - 1))) for i in range(points)]


SHAPES = (
    [("side_to_side", _line(d)) for d in (-15, 0, 15)]
    + [("up_down", _line(d)) for d in (75, 90, 105)]
    + [("circle", _ellipse(w, h)) for w, h in ((1, 1), (0.7, 1), (1, 0.7))]
    + [("other", _line(d)) for d in (45, 135)]        # diagonals mean nothing
)


def _points(path):
    # DollarPy's scaling expects coordinates that are never negative.
    left, top = min(x for x, _ in path), min(y for _, y in path)
    return [Point(x - left, y - top, 1) for x, y in path]


def recognize(path, is_wave=False):
    """Name a finished movement: (name or None, DollarPy score)."""
    width = max(x for x, _ in path) - min(x for x, _ in path)
    height = max(y for _, y in path) - min(y for _, y in path)
    size = max(width, height)
    length = sum(math.dist(a, b) for a, b in zip(path, path[1:]))
    if size < MIN_SIZE or (length < 1.6 * size and not is_wave):
        return None, 0.0                              # too small, or just a move elsewhere
    # Fresh templates every time: DollarPy adds points to the ones it is given.
    recognizer = Recognizer([Template(name, _points(shape)) for name, shape in SHAPES])
    name, score = recognizer.recognize(_points(path))
    if name == "circle" and math.dist(path[0], path[-1]) > 0.6 * size:
        name = "other"                                # an open curve
    return (name if name != "other" and score >= MIN_SCORE else None), float(score)


def _swings(values):
    """Where each swing back or forth begins, ignoring small shaking."""
    starts, low, high, direction = [], 0, 0, 0        # low, high: positions of the extremes
    for i, v in enumerate(values):
        low = i if v < values[low] else low
        high = i if v > values[high] else high
        if direction <= 0 and v - values[low] >= SWING_SIZE:
            starts.append(low)
            direction, high = 1, i
        elif direction >= 0 and values[high] - v >= SWING_SIZE:
            starts.append(high)
            direction, low = -1, i
    return starts


class MovementRecorder:
    """Cuts the tool's path into movements: still -> moving -> still."""

    def __init__(self):
        self._recent = deque()
        self._trail = deque()
        self._checked = 0.0
        self._anchor = None
        self._path = None
        self._started = 0.0

    @property
    def moving(self):
        return self._path is not None

    def _wave(self, x, y, now):
        self._trail.append((now, x, y))
        while now - self._trail[0][0] > WAVE_SECONDS:
            self._trail.popleft()
        if now - self._checked < 0.25:                # DollarPy takes a while; keep drawing smooth
            return None
        path = [(px, py) for _, px, py in self._trail]
        for axis, name in enumerate(("side_to_side", "up_down")):
            starts = _swings([p[axis] for p in path])
            if len(starts) >= WAVE_SWINGS:
                self._checked = now
                # The first swing may include what the tool did just before the wave.
                result = recognize(path[starts[1 - WAVE_SWINGS]:], is_wave=True)
                if result[0] == name:
                    return result
        return None

    def update(self, x, y, now):
        wave = self._wave(x, y, now)
        if wave:
            self.__init__()                           # one wave, one action
            return wave
        self._recent.append((now, x, y))
        window = STILL_SECONDS if self._path is None else END_SECONDS
        while now - self._recent[0][0] > window:
            self._recent.popleft()
        xs, ys = [p[1] for p in self._recent], [p[2] for p in self._recent]
        still = (
            len(self._recent) >= 3 and now - self._recent[0][0] >= window * 0.7
            and max(max(xs) - min(xs), max(ys) - min(ys)) < STILL_RANGE
        )
        if self._path is None:
            if still:
                self._anchor = (mean(xs), mean(ys))
            elif self._anchor and math.dist(self._anchor, (x, y)) > MOVE_START:
                self._path, self._started = [self._anchor, (x, y)], now
            return None
        self._path.append((x, y))
        if now - self._started > MAX_SECONDS:
            self._path = self._anchor = None          # wandering around, not a movement
            self._recent.clear()
        elif still:
            path, self._path = self._path, None
            self._anchor = (mean(xs), mean(ys))
            return recognize(path)
        return None


# ---------------- background ----------------
def _overlap(a, b):
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    both = w * h
    return both / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - both)


class Background:
    """Remembers boxes that keep appearing in one spot, so furniture isn't taken for a tool."""

    SAME, TIMES, SECONDS, KEEP = 0.7, 8, 2.0, 60.0

    def __init__(self):
        self._seen = []       # [box, first seen, last seen, times]

    def known(self, box):
        return any(
            times >= self.TIMES and last - first >= self.SECONDS and _overlap(box, old) >= self.SAME
            for old, first, last, times in self._seen
        )

    def add(self, box, now):
        self._seen = [s for s in self._seen if now - s[2] < self.KEEP]
        for entry in self._seen:
            if _overlap(box, entry[0]) >= self.SAME:
                entry[0] = [old + (new - old) * 0.1 for old, new in zip(entry[0], box)]
                entry[2], entry[3] = now, entry[3] + 1
                return
        self._seen.append([box, now, now, 1])


# ---------------- the tool in the hand ----------------
def _center(box):
    return (box[0] + box[2]) / 2 * FRAME_ASPECT, (box[1] + box[3]) / 2


def _lean(box):
    return (box[2] - box[0]) * FRAME_ASPECT / max(box[3] - box[1], 1e-6)


def _in_hand(box, grip):
    return (box[0] - HAND_MARGIN <= grip[0] <= box[2] + HAND_MARGIN
            and box[1] - HAND_MARGIN <= grip[1] <= box[3] + HAND_MARGIN)


class ToolTracker:
    def __init__(self):
        self._background = Background()
        self._action_id = 0
        self._action = None
        self._acted = 0.0
        self._drop()

    def _drop(self):
        self._box = None
        self._partial_since = None
        self._last = self._since = 0.0
        self._scores = {}
        self.tool = None
        self._drawing = False
        self._votes = deque(maxlen=3)
        self._side = None
        self._tip = None
        self._centers = deque(maxlen=3)
        self._movement = MovementRecorder()

    def update(self, found, grip, now):
        """found: YoloDetector's {name: (confidence, box)}. grip: fingertips [x, y] or None.

        Returns found without the background, for the tool choice in tool_service.
        """
        found = {n: (c, b) for n, (c, b) in found.items() if not self._background.known(b)}
        if grip:                                      # a tool away from the visible hand isn't in use
            for name in [n for n, (_, b) in found.items() if not _in_hand(b, grip)]:
                self._background.add(found.pop(name)[1], now)
        if self._box and now - self._last > LOST_SECONDS:
            self._drop()

        mine = self._pick(found, grip)
        for name, (_, box) in found.items():
            if grip:
                break                                 # what is left is in the hand
            if mine is None or _overlap(box, found[mine][1]) < 0.3:
                self._background.add(box, now)
        if mine is None:
            if now - self._last > LINE_GAP_SECONDS:
                self._drawing = False
                self._votes.clear()
                self._tip = None
            return found if grip else {n: f for n, f in found.items()
                                              if f[0] >= SURE_CONFIDENCE or self._plausible(*f)}

        if self._box is None:
            self._since = now
        self._box, self._last = self._whole(found[mine][1], now), now
        self._decide(found, now)
        self._follow(grip, now)
        return found

    @staticmethod
    def _plausible(confidence, box):
        """Could be a tool even though the hand isn't visible."""
        return (confidence >= START_CONFIDENCE and box[2] - box[0] <= MAX_START_WIDTH
                and _lean(box) <= MAX_START_LEAN)

    def _pick(self, found, grip):
        if self._box:
            near = [n for n, (_, b) in found.items() if math.dist(_center(b), _center(self._box)) <= MAX_JUMP]
            # Several names can fit the same tool: take the box most like the last one.
            return max(near, key=lambda n: (_overlap(found[n][1], self._box), found[n][0])) if near else None
        fresh = [
            (c, n) for n, (c, b) in found.items()
            if (c >= IN_HAND_CONFIDENCE if grip else self._plausible(c, b))
        ]
        return max(fresh)[1] if fresh else None

    def _whole(self, box, now):
        """Fill in a tool that is half hidden by the hand or blurred by a fast movement.

        YOLO then boxes only one end, which would throw the tip across the canvas. The end
        that moved least is the real one; the other is put back at the tool's known length.
        """
        if self._box is None:
            return box
        old = self._box
        ratios = [(box[i + 2] - box[i]) / max(old[i + 2] - old[i], 1e-6) for i in (0, 1)]
        # A hidden part makes the box shorter. Tilting also makes it wider, and standing
        # the tool up only makes it narrower, so neither of those counts.
        if ratios[1] >= PARTIAL_SHRINK or ratios[0] > 1 / PARTIAL_SHRINK:
            self._partial_since = None
            if ratios[1] > 1 / PARTIAL_SHRINK and ratios[0] >= PARTIAL_SHRINK:
                self._movement = MovementRecorder()   # the rest of the tool appeared: not a movement
            return box
        if self._partial_since is None:
            self._partial_since = now
        if now - self._partial_since > PARTIAL_SECONDS:
            self._partial_since = None
            self._movement = MovementRecorder()
            return box
        whole = list(box)
        for i in (0, 1):
            if ratios[i] < PARTIAL_SHRINK:
                size = old[i + 2] - old[i]
                if abs(box[i] - old[i]) <= abs(box[i + 2] - old[i + 2]):
                    whole[i + 2] = box[i] + size
                else:
                    whole[i] = box[i + 2] - size
        return whole

    def _decide(self, found, now):
        """Settle on pen / pencil / eraser once, so it can't change in the middle of a line."""
        if self.tool:
            return
        for name, (confidence, box) in found.items():
            if math.dist(_center(box), _center(self._box)) <= MAX_JUMP:
                self._scores[name] = self._scores.get(name, 0.0) + confidence
        ranked = sorted(self._scores, key=self._scores.get, reverse=True)
        clear = len(ranked) == 1 or self._scores[ranked[0]] >= DECIDE_LEAD * self._scores[ranked[1]]
        if now - self._since >= (DECIDE_SECONDS if clear else DECIDE_LATEST):
            self.tool = ranked[0]

    def _follow(self, grip, now):
        left, top, right, bottom = self._box
        lean = _lean(self._box)
        if max((right - left) * FRAME_ASPECT, bottom - top) >= MIN_TILT_SIZE:
            self._votes.append(bool(lean >= (LIFT_LEAN if self._drawing else DRAW_LEAN)))
        was_drawing = self._drawing
        agreed = len(self._votes) == self._votes.maxlen and len(set(self._votes)) == 1
        if self.tool and agreed:
            self._drawing = self._votes[0]

        if self._drawing:
            if not was_drawing or self._side is None:
                # The fingers hold a tool near its tip, so the tip is the lower corner next to them.
                if grip:
                    self._side = "left" if abs(grip[0] - left) <= abs(grip[0] - right) else "right"
                self._side = self._side or "left"
                self._tip = None                      # start the line at the new tip
            tip = (left if self._side == "left" else right, bottom)
        else:
            tip = ((left + right) / 2, bottom)
        if self._tip:
            slow, fast = TIP_SMOOTHING
            follow = min(fast, slow + 6 * math.dist(self._tip, tip))
            tip = tuple(old + (new - old) * follow for old, new in zip(self._tip, tip))
        self._tip = tip

        if self._drawing:
            self._centers.clear()
            self._movement = MovementRecorder()       # a drawn circle is a circle, not "clear"
            return
        self._centers.append(_center(self._box))
        if now - self._acted < ACTION_PAUSE:
            return
        x, y = (median(values) for values in zip(*self._centers))
        result = self._movement.update(x, y, now)
        if result and (result[0] or result[1]):       # a real movement, known or not
            self._action_id += 1
            self._acted = now
            self._movement = MovementRecorder()
            self._action = {"id": self._action_id, "name": result[0], "score": round(result[1], 2)}

    def snapshot(self):
        step = None                                   # what the screen tells the player to do
        if self._box:
            big = self._box[3] - self._box[1] >= TOO_CLOSE_SIZE
            if self.tool is None:
                step = "checking"
            elif big and self._box[3] >= CUT_OFF:
                step = "too_close"
            elif self._drawing:
                step = "drawing"
            else:
                step = "moving" if self._movement.moving else "ready"
        canvas = None
        if self._tip:
            left, top, right, bottom = DRAW_AREA
            canvas = [round((self._tip[0] - left) / (right - left), 4),
                      round((self._tip[1] - top) / (bottom - top), 4)]
        return {
            "tracking": self._box is not None,
            "tool": self.tool,                        # None until it is sure
            "drawing": self._drawing,
            "step": step,
            "tip": [round(v, 4) for v in self._tip] if self._tip else None,   # in the camera picture
            "canvas": canvas,                         # the same point, 0-1 over the canvas
            "action": self._action,
        }
