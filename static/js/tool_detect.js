// Real pen, pencil and eraser on the drawing page. The camera side is in
// services/tool_service.py (which tool?) and services/tool_actions.py (what is it doing?).
//   tilted -> draws        upright -> only moves
//   upright + side to side -> undo,  circle -> clear,  up and down -> finish
(function () {
  if (!window.drawing) return;
  const badge = document.getElementById("cam-tool");
  const note = document.getElementById("tool-note");
  const timer = document.getElementById("timer");
  const names = { pen: "Pen", pencil: "Pencil", eraser: "Eraser" };
  const RESULT_MS = 2500;
  const EDGE = 0.05;              // the tip may leave the canvas this far before the line stops
  const steps = {
    checking: () => "Hold it upright and still…",
    too_close: () => "Move back a little: I can't see the tip",
    drawing: (tool) => (tool === "eraser" ? "Erasing · upright to stop" : `Drawing with the ${tool} · upright to stop`),
    ready: () => "Tilt to draw · or wave:  ↔ Undo  ↕ Finish  ⟳ Clear",
    moving: () => "Keep going ↔ ↕ · after a circle, hold still",
  };
  let hand = null;
  let holding = false;
  let followed = null;
  let lastAction = null;          // null until the first answer, so old movements don't count
  let result = "";
  let resultUntil = 0;

  function show(text) {
    badge.hidden = !text;
    badge.textContent = text || "";
  }
  function showResult(text) {
    result = text;
    resultUntil = performance.now() + RESULT_MS;
  }
  function showNote() {
    const fresh = performance.now() < resultUntil;
    const asking = document.querySelector("dialog[open]") || drawing.isLocked();
    let text = "";
    if (fresh) text = result;
    else if (hand?.tracking) text = steps[hand.step]?.(hand.tool) || "";
    else if (holding) text = "Hold your tool upright to start";
    note.textContent = text;
    note.hidden = !text || Boolean(asking);
    note.classList.toggle("is-result", fresh);
  }

  // The question's buttons are pressed by hand, so say how.
  function explainAnswer() {
    const dialog = document.querySelector("dialog[open] .modal-body");
    if (!dialog) return;
    const tip = document.createElement("p");
    tip.className = "tool-answer";
    tip.textContent = "Put the tool down, then pinch your answer.";
    dialog.appendChild(tip);
    dialog.closest("dialog").addEventListener("close", () => tip.remove(), { once: true });
  }

  // What a movement does depends on what is happening in the game right now.
  function act(name) {
    if (document.querySelector("dialog[open]") || drawing.isLocked()) return;
    if (!name) return showResult("I didn't catch that. Try ↔, ⟳ or ↕");
    const card = document.querySelector(`[data-move="${name}"]`);
    card?.classList.add("is-done");
    setTimeout(() => card?.classList.remove("is-done"), RESULT_MS);
    if (drawing.isEmpty()) return showResult("Nothing drawn yet");
    if (name === "side_to_side") {
      drawing.undo();
      return showResult("↔ Last line undone");
    }
    if (name === "circle") {
      if (timer.classList.contains("is-low")) return showResult("Almost out of time: drawing kept");
      drawing.clear();
    }
    if (name === "up_down") drawing.finish();
    explainAnswer();
  }

  window.toolDetect = {
    // Gripping a tool looks like a Pinch or a Giza, so site_gestures.js ignores the hand
    // while this is true. Otherwise showing a tool would scribble or pause the game.
    isHolding: () => holding,

    // Moves the drawing cursor with the tool. False = leave it to the hand gestures.
    control() {
      if (!hand?.tracking) return false;
      const spot = hand.canvas;
      const usable = spot && hand.tool && hand.step !== "too_close" && !document.querySelector("dialog[open]")
        && spot.every((v) => v >= -EDGE && v <= 1 + EDGE);
      if (!usable) {
        drawing.handState("holding");
        return true;
      }
      const [x, y] = spot.map((v) => Math.min(1, Math.max(0, v)));
      drawing.handMove(x, y, hand.drawing, `${names[hand.tool]} · ${hand.drawing ? "Drawing" : "Moving"}`);
      return true;
    },

    update(state) {
      if (!state) return;
      holding = state.holding;
      hand = state.hand;
      if (!state.available) { show("Tool detection off"); badge.title = state.error || ""; return; }
      const tool = hand.tool || state.seen;
      show(tool ? names[tool] : "");
      // Follow each tool once, so choosing another one by hand isn't undone.
      if (hand.tool && hand.tool !== followed) drawing.setTool(hand.tool);
      if (hand.tool || !hand.tracking) followed = hand.tool;

      const id = hand.action?.id || 0;
      if (lastAction !== null && id > lastAction) act(hand.action.name);
      lastAction = id;
      showNote();
    },
  };
})();
