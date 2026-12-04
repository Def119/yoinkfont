export function drawMetricsPreview(canvas, {saved, draft}) {
  const context = canvas.getContext("2d");
  const {width, height} = canvas;
  const styles = getComputedStyle(canvas);
  const origin = Math.round(.2 * width);
  const baseline = Math.round(.72 * height) + .5;
  const padding = 16;
  const outlines = saved ? [saved, draft] : [draft];
  const minX = Math.min(-230, ...outlines.map((item) => item.bounds[0] - 60));
  const maxX = Math.max(1100, ...outlines.map((item) => Math.max(item.bounds[2], item.advance) + 60));
  const minY = Math.min(-380, ...outlines.map((item) => item.bounds[1] - 60));
  const maxY = Math.max(1250, ...outlines.map((item) => item.bounds[3] + 60));
  const scale = Math.min(
    (origin - padding) / -minX, (width - origin - padding) / maxX,
    (height - baseline - padding) / -minY, (baseline - padding) / maxY,
  );

  context.clearRect(0, 0, width, height);
  context.lineWidth = 1;
  context.strokeStyle = styles.getPropertyValue("--control");
  for (const x of [origin, origin + draft.advance * scale]) {
    context.beginPath();
    context.moveTo(x, padding);
    context.lineTo(x, height - padding);
    context.stroke();
  }
  context.strokeStyle = styles.getPropertyValue("--accent");
  context.beginPath();
  context.moveTo(padding, baseline);
  context.lineTo(width - padding, baseline);
  context.stroke();
  context.fillStyle = styles.getPropertyValue("--accent");
  context.font = "12px system-ui";
  context.textAlign = "right";
  context.textBaseline = "bottom";
  context.fillText("Baseline", width - padding, baseline - 5);

  context.save();
  context.translate(origin, baseline);
  context.scale(scale, -scale);
  context.fillStyle = styles.getPropertyValue("--ink");
  if (saved && saved.path !== draft.path) {
    context.globalAlpha = .18;
    context.fill(new Path2D(saved.path));
  }
  context.globalAlpha = 1;
  context.fill(new Path2D(draft.path));
  context.restore();
}
