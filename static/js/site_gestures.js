// The local camera sends hand, eye, face and drawing tool updates in one stream.
// Older servers and browsers can still use /api/gestures/state.
(function () {
  const status = document.getElementById("gesture-dock-status");
  const pointer = document.getElementById("gesture-pointer");
  const HAND_GAP_MS = 150;
  function cameraUrl(route) {
    const params = new URLSearchParams();
    if (!document.querySelector("#face-found, #admin-face-submit")) params.set("identity", "0");
    if (route !== "start" && window.toolDetect) params.set("tools", "1");
    return `/api/gestures/${route}${params.size ? "?" + params : ""}`;
  }
  const labels = {
    pinch: "Detected: Pinch",
    open_palm: "Detected: Open palm",
    giza: "Detected: Giza",
  };
  let enabled = true;
  let stream = null;
  let pollTimer = null;
  let lastSequence = -1;
  let lastGesture = null;
  let hovered = null;
  let gapTimer = null;
  let animation = null;
  let target = null;
  let position = null;
  let lastPaint = 0;

  function setStatus(message) {
    if (status.textContent !== message) status.textContent = message;
  }

  function setHover(target) {
    if (hovered === target) return;
    hovered?.classList.remove("gesture-hover");
    hovered = target;
    hovered?.classList.add("gesture-hover");
  }

  function targetAt(x, y) {
    const element = document.elementFromPoint(x, y);
    return element?.closest(
      ".gesture-target, a, button, label, summary, [role='button']"
    ) || null;
  }

  function drawingPosition(x, y) {
    const canvasWrap = document.getElementById("canvas-wrap");
    if (!canvasWrap) return null;
    const rect = canvasWrap.getBoundingClientRect();
    if (x < rect.left || x > rect.right || y < rect.top || y > rect.bottom) return null;
    return [(x - rect.left) / rect.width, (y - rect.top) / rect.height];
  }

  function clearPointer(gesture) {
    clearTimeout(gapTimer);
    gapTimer = null;
    cancelAnimationFrame(animation);
    animation = target = position = null;
    lastGesture = gesture;
    pointer.hidden = true;
    pointer.classList.remove("is-pinching");
    setHover(null);
  }
  function hidePointer(gesture) {
    clearPointer(gesture);
    window.drawing?.handState(gesture);
  }

  // Interpolate at display refresh rate. Damp small tremors more than fast
  // movement. Hit testing and drawing always use the same point as the cursor.
  function paint(now) {
    animation = null;
    const { x, y, gesture } = target;
    const dx = x - position.x, dy = y - position.y;
    const distance = Math.hypot(dx, dy);
    const tau = Math.max(12, 42 - distance);
    const weight = distance < 0.5 ? 1 : 1 - Math.exp(-(now - lastPaint) / tau);
    lastPaint = now;
    position.x += dx * weight;
    position.y += dy * weight;
    const point = drawingPosition(position.x, position.y);
    const control = targetAt(position.x, position.y);
    pointer.hidden = false;
    pointer.style.transform = `translate3d(${position.x}px, ${position.y}px, 0) translate(-50%, -50%)`;
    pointer.classList.toggle("is-pinching", gesture === "pinch");
    setHover(control);

    if (point && gesture) {
      window.drawing?.handMove(point[0], point[1], gesture === "pinch");
    } else {
      window.drawing?.handState(gesture);
    }
    if (gesture === "pinch" && lastGesture !== "pinch" && !point && control) {
      const disabled = control.matches(":disabled, [aria-disabled='true']")
        || control.querySelector(":disabled");
      if (!disabled) control.click();
    }
    if (gesture) lastGesture = gesture;
    if (weight < 1) animation = requestAnimationFrame(paint);
  }

  function processState(state) {
    if (!enabled) return;
    window.gaze?.update(state.gaze);
    window.face?.update(state.face);
    window.toolDetect?.update(state.tool);
    if (!state.running) {
      showStopped(state.error
        ? `Gesture recognition unavailable: ${state.error}`
        : "Gesture recognition stopped");
      return;
    }
    if (window.toolDetect?.control()) {       // drawing with the real tool, even if the hand is hidden
      clearPointer("pinch");                  // putting it down must not click a button
      setStatus("Using the tool in your hand");
      return;
    }
    if (window.toolDetect?.isHolding()) {
      // Cancel queued pointer movement so gripping a tool can't draw or pause.
      hidePointer("holding");
      lastGesture = "pinch";  // Releasing the tool must not click a button.
      setStatus("Tool in hand · hold it upright to start");
      return;
    }
    if (state.sequence === lastSequence) return;
    lastSequence = state.sequence;

    const gesture = state.gesture;
    const tracked = state.hand_detected && Number.isFinite(state.x) && Number.isFinite(state.y);
    if (!tracked || (!gesture && lastGesture === "pinch")) {
      // Freeze briefly across a dropped sample. Never extrapolate a stroke,
      // re-click a button or keep drawing indefinitely on a missing hand.
      cancelAnimationFrame(animation);
      animation = null;
      if (gapTimer === null && lastGesture !== "lost") {
        gapTimer = setTimeout(() => {
          hidePointer("lost");
          window.handStatus?.set("lost");
          setStatus("Show your hand");
        }, HAND_GAP_MS);
      }
      return;
    }

    if (lastGesture === "lost") lastGesture = null;
    const x = state.x * innerWidth, y = state.y * innerHeight;
    if (gapTimer !== null && position && Math.hypot(x - position.x, y - position.y) > 0.12 * innerWidth) {
      // Reacquiring a distant hand must not connect two unrelated strokes.
      window.drawing?.handLost();
      position = null;
    }
    clearTimeout(gapTimer);
    gapTimer = null;
    setStatus(labels[gesture] || "Hand detected · hold a gesture steady");
    window.handStatus?.set("hand");
    const pauseDialog = document.getElementById("pause-dialog");
    if (gesture === "giza") {
      hidePointer("giza");
      if (pauseDialog && !pauseDialog.open) window.game?.pause();
      return;
    }
    // A palm already held when gaze pauses the game must not instantly
    // cancel the pause. A deliberate new open palm still resumes as usual.
    if (gesture === "open_palm" && pauseDialog?.open
        && (lastGesture !== "open_palm" || !window.gaze?.isAway())) {
      window.game?.resume();
    }
    target = { x, y, gesture };
    if (!position) position = { x, y };
    if (animation === null) animation = requestAnimationFrame(paint);
  }

  function disconnect() {
    enabled = false;
    stream?.close();
    stream = null;
    clearTimeout(pollTimer);
    hidePointer("lost");
    document.querySelectorAll(".cam-feed").forEach((image) => {
      image.removeAttribute("src");
      image.hidden = true;
    });
  }

  function showStopped(message) {
    disconnect();
    window.handStatus?.set("mouse");
    setStatus(message);
  }

  async function pollState() {
    if (!enabled) return;
    try {
      const response = await fetch(cameraUrl("state"), { cache: "no-store" });
      if (!response.ok) throw new Error("Could not read gesture state.");
      processState(await response.json());
    } catch (error) {
      showStopped(`Gesture control error: ${error.message}`);
      return;
    }
    if (enabled) pollTimer = setTimeout(pollState, 33);
  }

  function listen() {
    if (!window.EventSource) return pollState();
    stream = new EventSource(cameraUrl("events"));
    stream.onmessage = (event) => processState(JSON.parse(event.data));
    stream.onerror = () => {
      stream?.close();
      stream = null;
      pollState();
    };
  }

  async function start() {
    enabled = true;
    setStatus("Starting camera and gesture recognizer…");
    try {
      const response = await fetch(cameraUrl("start"), { method: "POST" });
      const result = await response.json();
      if (!enabled) return;
      if (!response.ok) throw new Error(result.error || "Could not start gesture control.");
      lastSequence = -1;
      lastGesture = null;
      const url = `/api/gestures/video?started=${Date.now()}`;
      document.querySelectorAll(".cam-feed").forEach((image) => {
        image.src = url;
        image.hidden = false;
      });
      setStatus("Show your hand");
      listen();
    } catch (error) {
      showStopped(`Gesture recognition unavailable: ${error.message}`);
    }
  }

  window.addEventListener("pagehide", disconnect);
  window.addEventListener("pageshow", (event) => { if (event.persisted) start(); });
  // The drawing page registers toolDetect after this script loads.
  document.addEventListener("DOMContentLoaded", start, { once: true });
})();
