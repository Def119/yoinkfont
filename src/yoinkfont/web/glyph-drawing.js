export function createGlyphDrawing(canvas, onChange) {
  const context = canvas.getContext("2d");
  const {width, height} = canvas;
  const baseline = 173;
  const strokes = [];
  let pointer;
  let frame;

  function render() {
    frame = undefined;
    const styles = getComputedStyle(canvas);
    context.clearRect(0, 0, width, height);
    context.font = "12px system-ui";
    context.textAlign = "right";
    for (const [y, color, label] of [
      [baseline - 100, "--control", "Lowercase height"], [baseline, "--accent", "Baseline"],
    ]) {
      context.strokeStyle = styles.getPropertyValue(color);
      context.fillStyle = styles.getPropertyValue(color === "--control" ? "--muted" : color);
      context.lineWidth = 1;
      context.beginPath();
      context.moveTo(12, y + .5);
      context.lineTo(width - 12, y + .5);
      context.stroke();
      context.fillText(label, width - 12, y - 5);
    }
    context.fillStyle = context.strokeStyle = styles.getPropertyValue("--ink");
    context.lineWidth = 7;
    context.lineJoin = context.lineCap = "round";
    for (const points of strokes) {
      const [x, y] = points[0];
      context.beginPath();
      if (points.length === 1) {
        context.arc(x, y, 3.5, 0, 2 * Math.PI);
        context.fill();
      } else {
        context.moveTo(x, y);
        for (const [nextX, nextY] of points.slice(1)) context.lineTo(nextX, nextY);
        context.stroke();
      }
    }
  }

  function redraw() {
    if (frame === undefined) frame = requestAnimationFrame(render);
  }

  function point(event) {
    const bounds = canvas.getBoundingClientRect();
    return [
      Math.max(0, Math.min(width - 1, Math.round((event.clientX - bounds.left) * width / bounds.width))),
      Math.max(0, Math.min(height - 1, Math.round((event.clientY - bounds.top) * height / bounds.height))),
    ];
  }

  canvas.addEventListener("pointerdown", (event) => {
    if (pointer !== undefined || event.button !== 0 || canvas.closest("fieldset").disabled ||
        strokes.length >= 64 || strokes.reduce((sum, stroke) => sum + stroke.length, 0) >= 4096) return;
    pointer = event.pointerId;
    canvas.setPointerCapture(pointer);
    strokes.push([point(event)]);
    redraw();
    onChange();
  });
  canvas.addEventListener("pointermove", (event) => {
    if (event.pointerId !== pointer || strokes.reduce((sum, stroke) => sum + stroke.length, 0) >= 4096) return;
    const stroke = strokes.at(-1);
    const [x, y] = point(event);
    const [lastX, lastY] = stroke.at(-1);
    if (Math.hypot(x - lastX, y - lastY) < 1.5) return;
    stroke.push([x, y]);
    redraw();
  });
  for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) {
    canvas.addEventListener(name, (event) => {
      if (event.pointerId !== pointer) return;
      pointer = undefined;
      onChange();
    });
  }

  return {
    hasInk: () => strokes.length > 0,
    active: () => pointer !== undefined,
    serialize: () => JSON.stringify(strokes),
    undo: () => {
      strokes.pop();
      redraw();
      onChange();
    },
    clear: () => {
      pointer = undefined;
      strokes.length = 0;
      redraw();
      onChange();
    },
  };
}
