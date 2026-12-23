import math
import random
import unittest

from services import tool_actions as ta

STEP = 1 / 12


class Player:
    """Moves a made-up tool in front of the detector."""

    def __init__(self, name="pen", seed=1):
        self.tracker, self.now, self.name = ta.ToolTracker(), 100.0, name
        self.rng = random.Random(seed)

    def show(self, x=0.5, y=0.5, tilted=False, name=None, grip=None, extra=None, size=0.4):
        self.now += STEP
        w, h = (size * 0.75, size * 0.9) if tilted else (0.07, size)
        jitter = lambda: self.rng.uniform(-0.006, 0.006)
        box = [x - w / 2 + jitter(), y - h / 2 + jitter(), x + w / 2 + jitter(), y + h / 2 + jitter()]
        found = {name or self.name: (0.6, box)}
        found.update(extra or {})
        self.tracker.update(found, grip, self.now)
        return self.tracker.snapshot()

    def hold(self, seconds=1.0, **kwargs):
        for _ in range(round(seconds / STEP)):
            state = self.show(**kwargs)
        return state

    def hide(self, seconds):
        for _ in range(round(seconds / STEP)):
            self.now += STEP
            self.tracker.update({}, None, self.now)
        return self.tracker.snapshot()

    def move(self, path, seconds=1.6):
        """path(0..1) -> (dx, dy) in camera heights, starting and ending with the tool still."""
        self.hold(1.0)
        n = round(seconds / STEP)
        for i in range(1, n + 1):
            dx, dy = path(i / n)
            self.show(0.5 + dx / ta.FRAME_ASPECT, 0.5 + dy)
        self.hold(1.0, x=0.5 + dx / ta.FRAME_ASPECT, y=0.5 + dy)
        action = self.tracker.snapshot()["action"]
        return action and action["name"]


def side(p):
    return 0.15 * math.sin(4 * math.pi * p), 0.01 * math.sin(9 * p)


def updown(p):
    return 0.01 * math.sin(9 * p), 0.13 * math.sin(4 * math.pi * p)


def circle(p, direction=1):
    a = 2 * math.pi * p * direction
    return 0.13 * math.sin(a), 0.13 * (1 - math.cos(a))


class MovementTests(unittest.TestCase):
    def test_the_three_movements(self):
        for seed in range(6):
            with self.subTest(seed=seed):
                self.assertEqual(Player(seed=seed).move(side), "side_to_side")
                self.assertEqual(Player(seed=seed).move(updown), "up_down")
                self.assertEqual(Player(seed=seed).move(lambda p: circle(p)), "circle")
                self.assertEqual(Player(seed=seed).move(lambda p: circle(p, -1)), "circle")

    def test_moving_somewhere_else_is_not_an_action(self):
        for end in ((0.3, 0), (0, 0.25), (0.25, 0.2)):
            self.assertIsNone(Player().move(lambda p: (end[0] * p, end[1] * p)))

    def test_a_wave_counts_at_once_and_need_not_return_to_the_start(self):
        # starts without holding still, drifts away, and never stops
        for axis, name in ((0, "side_to_side"), (1, "up_down")):
            player, seen = Player(), []
            for i in range(26):
                d = [0.12 * math.sin(2 * math.pi * i / 13), 0.0]
                d[0] += 0.004 * i
                dx, dy = d if axis == 0 else d[::-1]
                seen.append(player.show(0.45 + dx / ta.FRAME_ASPECT, 0.45 + dy)["action"])
            self.assertEqual({a["name"] for a in seen if a}, {name})

    def test_a_wave_right_after_moving_the_tool(self):
        player = Player()
        for i in range(12):                           # a quick move down and across...
            player.show(0.25 + 0.02 * i, 0.3 + 0.015 * i)
        for i in range(20):                           # ...straight into a wave
            state = player.show(0.48 + 0.09 * math.sin(2 * math.pi * i / 13), 0.47)
        self.assertEqual(state["action"]["name"], "side_to_side")

    def test_one_long_wave_is_one_action(self):
        player = Player()
        for i in range(30):                           # 2.5 seconds of waving, then still
            player.show(0.45 + 0.09 * math.sin(2 * math.pi * i / 13), 0.45)
        self.assertEqual(player.hold(2, x=0.45, y=0.45)["action"]["id"], 1)

    def test_a_diagonal_is_not_one_of_the_three(self):
        d = lambda p: (0.12 * math.sin(4 * math.pi * p), 0.12 * math.sin(4 * math.pi * p))
        self.assertIsNone(Player().move(d))

    def test_holding_still_does_nothing(self):
        self.assertIsNone(Player().hold(8)["action"])

    def test_a_circle_drawn_with_the_tilted_tool_is_only_a_drawing(self):
        player = Player()
        player.hold(1)
        player.hold(1, tilted=True)
        for i in range(24):
            dx, dy = circle(i / 23)
            state = player.show(0.5 + dx, 0.5 + dy, tilted=True)
        self.assertTrue(state["drawing"])
        self.assertIsNone(player.hold(1.5)["action"])


class DrawingTests(unittest.TestCase):
    def test_upright_moves_and_tilted_draws(self):
        player = Player()
        self.assertFalse(player.hold(1)["drawing"])
        self.assertTrue(player.hold(0.5, tilted=True)["drawing"])
        self.assertFalse(player.hold(0.5)["drawing"])

    def test_the_tip_is_the_lower_corner_next_to_the_fingers(self):
        for grip_x, side_x in ((0.38, 0.35), (0.62, 0.65)):
            player = Player()
            player.hold(1)
            state = player.hold(1, tilted=True, grip=[grip_x, 0.62])
            self.assertAlmostEqual(state["tip"][0], side_x, delta=0.02)
            self.assertAlmostEqual(state["tip"][1], 0.68, delta=0.02)

    def test_the_tool_cannot_change_in_the_middle_of_a_line(self):
        player = Player()
        self.assertEqual(player.hold(1)["tool"], "pen")
        self.assertEqual(player.hold(3, tilted=True, name="eraser")["tool"], "pen")
        player.hide(1.5)
        self.assertEqual(player.hold(1, name="eraser")["tool"], "eraser")

    def test_a_short_dropout_keeps_the_line_and_a_long_one_ends_it(self):
        player = Player()
        player.hold(1)
        player.hold(1, tilted=True)
        self.assertTrue(player.hide(0.25)["drawing"])
        self.assertFalse(player.hide(0.5)["drawing"])

    def test_too_close_to_see_the_tip(self):
        self.assertEqual(Player().hold(1, y=0.66, size=0.7)["step"], "too_close")

    def test_background_is_ignored(self):
        shelf = {"pencil": (0.6, [0.71, 0.09, 1.0, 0.49])}
        player = Player()
        for _ in range(60):
            player.now += STEP
            left = player.tracker.update(shelf, None, player.now)
        self.assertEqual(left, {})
        self.assertFalse(player.tracker.snapshot()["tracking"])
        self.assertEqual(player.hold(1, extra=shelf)["tool"], "pen")

    def test_a_tilted_tool_in_the_hand_is_picked_up(self):
        state = Player().hold(1.5, tilted=True, grip=[0.4, 0.6])
        self.assertEqual((state["tool"], state["drawing"]), ("pen", True))

    def test_a_half_hidden_tool_does_not_move_the_tip(self):
        player = Player()
        before = player.hold(1.5)["tip"]
        for _ in range(4):                            # YOLO sees only the top half
            player.now += STEP
            player.tracker.update({"pen": (0.4, [0.465, 0.3, 0.535, 0.48])}, None, player.now)
            tip = player.tracker.snapshot()["tip"]
            self.assertAlmostEqual(tip[1], before[1], delta=0.02)

    def test_a_box_that_flickers_between_half_and_whole_is_not_a_movement(self):
        player = Player()
        player.hold(1.5)
        for i in range(60):
            if i // 9 % 2:
                player.now += STEP
                player.tracker.update({"eraser": (0.5, [0.465, 0.3, 0.535, 0.5])}, None, player.now)
            else:
                player.show()
        self.assertIsNone(player.hold(1.5)["action"])

    def test_only_the_tool_at_the_fingers_counts(self):
        shelf = {"pencil": (0.7, [0.7, 0.1, 0.78, 0.6])}
        player = Player()
        for _ in range(12):
            player.now += STEP
            left = player.tracker.update(shelf, [0.3, 0.6], player.now)
        self.assertEqual(left, {})
        self.assertFalse(player.tracker.snapshot()["tracking"])
        self.assertEqual(player.hold(1, extra=shelf, grip=[0.5, 0.6])["tool"], "pen")


if __name__ == "__main__":
    unittest.main()
