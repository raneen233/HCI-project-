# HCI Project — Skribble

## Run locally

Install the requirements in the project's Python environment, then start Flask:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

Open `http://127.0.0.1:5000` and gesture recognition starts automatically. Allow
the local app to access the webcam. Gesture recognition runs on the computer running Flask; the
camera frames are not sent to an external service. Keep `gesture_dataset.json` in
the project root so DollarPy can load the saved templates. The camera preview
appears on the drawing page only.

## Gestures

- **Open palm** moves the on-screen pointer.
- **Pinch** selects the control under the pointer; on the drawing canvas, pinch
  and move to draw.
- **Giza** (fist with thumb and pinkie pointing outward) pauses an active game.
  Open your palm to resume.
- The same pointer and pinch navigation work in the admin console.

Mouse and touch controls remain available. If the browser disconnects, the
camera service stops after a short idle timeout.

Signed-in players can open **My dashboard** from the welcome menu to see their
completed games, opponents, scores, wins, losses, and draws. Match history is
stored locally in `data/player_stats.json`.

## Pen, pencil and eraser detection (YOLO26)

On the drawing screen, hold an object up to the camera to change the drawing tool.
The model was trained on webcam clips of these three objects:

| Hold up | Tool |
|---|---|
| Blue-capped pen | Pen |
| Blue mechanical pencil | Pencil |
| Dark-capped pen (stands in for the eraser) | Eraser |

It shares the webcam with hand tracking: `services/gesture_service.py` hands frames to
`services/tool_service.py`, which runs in its own thread and only while a drawing page is
open. The drawing page requests `tools=1` on the `/api/gestures/events` stream
or the `/api/gestures/state` polling fallback. `static/js/tool_detect.js` handles
the result. Tools can still be picked by hand.
While an object is held up, hand gestures are ignored, because gripping a pen looks like a
Pinch or a Giza. The object itself draws instead (`services/tool_actions.py`): tilted draws
at its tip, upright only moves. DollarPy recognizes movements of the upright tool: wave side
to side = undo, wave up and down = finish (asks first), circle = clear (asks first).

It needs only `openvino` (in `requirements.txt`), not PyTorch or Ultralytics. Without it the
game still runs and the camera card says "Tool detection off". The model is in
`models/tool_detector/`.

**Retraining (optional).** Use a separate environment, because these packages can clash with the
game's:

```powershell
python -m pip install -r requirements-training.txt
python scripts/build_dataset.py            # public pen/pencil/eraser photos
python scripts/add_webcam_samples.py       # webcam-style versions of them
python scripts/collect_custom_samples.py   # your own objects, from your webcam
python scripts/train_yolo26.py --model models/stationery_yolo26.pt --freeze 0 --epochs 40 --imgsz 416 --patience 40
```

`python detect_tools.py --source 0` tries a trained model on the webcam without the game. The
trainable weights are in `models/*.pt`: `stationery_yolo26.pt` (our objects),
`stationery_yolo26_general.pt` and `stationery_yolo26s.pt` (public photos only). The game itself
uses the converted copy in `models/tool_detector/`, so convert a retrained model with
`yolo export model=models/stationery_yolo26.pt format=openvino imgsz=416 dynamic=True` and copy the
`.xml` and `.bin` files there.

## Eye tracking (Phase IV)

Gaze tracking uses [GazeTracking](https://github.com/antoinelame/GazeTracking) (MIT licence).
It shares the webcam with hand tracking: `services/gesture_service.py` hands every
frame to `services/gaze_service.py`, which runs in its own thread so the hand pointer
stays smooth. The browser receives hand, gaze and face updates together through
`/api/gestures/events` (Server-Sent Events). It falls back to polling
`/api/gestures/state` if streaming is unavailable.

**Setup (once per laptop):** clone GazeTracking next to this project and install it
into this project's `.venv`:

```powershell
cd C:\Projects
git clone https://github.com/antoinelame/GazeTracking.git
cd HCI-project-
.\.venv\Scripts\activate
pip install -e ..\GazeTracking
```

**Using it**

- **Calibrate:** Game Setup → "Eye tracking: … calibrate", or click the 👁 chip at the
  bottom of any screen. Each player follows a dot to 5 spots (about 10 s).
- **Heatmap:** `http://127.0.0.1:5000/heatmap` (also linked from the results screen).
  When you stop the Flask program, it saves and opens an offline heatmap report at
  `data/gaze_heatmap_report.html`. This report can be viewed after the server is closed.
  "Download CSV" on the live heatmap exports seconds-per-area for every visit, for the
  experiments / ANOVA.
- **Keys:** `G` shows/hides the gaze dot. `Shift+G` makes the mouse act as your eyes
  (testing without a camera).

**Adaptive interface** (`static/js/gaze_adapt.js`)

1. Look away while drawing → the game pauses so no time is lost. Elsewhere → a reminder banner.
2. Keep checking the gesture guide → it grows and starts big next round (novice).
   Never look at it → it folds away to give the canvas room (expert).
3. Under 10 s left and you haven't looked at the timer → the timer grows and says "hurry!".
4. Guessing: staring at the drawing but never at the answers → the answers pulse.
5. The word card / answer you're looking at gets a soft highlight, so a pinch confirms it.

## Tracking and performance

- Hand matching uses the saved DollarPy templates. NumPy evaluates the same
  greedy matches in batches. A three-of-five vote confirms the gesture while
  the pointer moves at the display refresh rate. A brief loss freezes the
  pointer for up to 150 ms before ending the stroke.
- Gaze direction changes after a sustained shift. Short blinks leave the
  indicator in place. Heatmap samples still run at 10 Hz.
- A mood takes two matching readings to appear and three of the last four
  to switch. Face ID still requires three consecutive matches. Outside sign-in,
  the browser requests `identity=0` to skip expensive face comparisons.
  Enrollment still captures full face encodings.

Run `python -m unittest discover -s tests -p "test_tracking.py"` in the project's
environment for camera-independent tracking tests. To check the tracking on your laptop,
try a slow line, a fast circle, a held pinch over a button, and a short blink.
Confirm that one pinch activates the button once and that looking away for
more than 2.5 seconds while drawing still pauses the game.
