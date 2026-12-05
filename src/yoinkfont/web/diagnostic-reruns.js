const el = (id) => document.getElementById(id);
const views = ["original", "rerun"];
const wait = () => new Promise((resolve) => setTimeout(resolve, 350));

function matchingRegion(box, words) {
  const area = (rect) => (rect[2] - rect[0]) * (rect[3] - rect[1]);
  let result;
  let best = .12;
  for (const word of words) {
    const other = word.box;
    const width = Math.max(0, Math.min(box[2], other[2]) - Math.max(box[0], other[0]));
    const height = Math.max(0, Math.min(box[3], other[3]) - Math.max(box[1], other[1]));
    const overlap = width * height;
    const score = overlap / (area(box) + area(other) - overlap);
    if (score > best) {
      best = score;
      result = word;
    }
  }
  return result;
}

function cropMask(id, image, box) {
  const canvas = el(id);
  canvas.hidden = !box;
  if (!box) return;
  const [left, top, right, bottom] = box;
  const width = right - left;
  const height = bottom - top;
  const scale = Math.min(4, 320 / Math.max(width, height));
  canvas.width = Math.max(1, Math.round(width * scale));
  canvas.height = Math.max(1, Math.round(height * scale));
  const context = canvas.getContext("2d");
  context.imageSmoothingEnabled = false;
  context.drawImage(image, left, top, width, height, 0, 0, canvas.width, canvas.height);
}

async function loadMask(url) {
  const image = new Image();
  image.src = url;
  await image.decode();
  return image;
}

export function createDiagnosticReruns(request, getRevision) {
  const section = el("diagnostic-reruns");
  const form = el("diagnostic-form");
  const contrast = el("diagnostic-contrast");
  const submit = el("diagnostic-submit");
  const history = el("diagnostic-run");
  const comparison = el("diagnostic-comparison");
  const text = el("diagnostic-text");
  const words = el("diagnostic-word");
  let source;
  let operation;
  let loaded;
  let originalContrast;
  let result;
  let faces = [];

  function notice(message) {
    el("diagnostic-status").textContent = message;
  }

  function clearComparison() {
    comparison.hidden = true;
    result = null;
    for (const face of faces) document.fonts.delete(face);
    faces = [];
    for (const view of views) el("diagnostic-" + view + "-mask").width = 0;
    el("diagnostic-report").removeAttribute("href");
  }

  function refreshControls() {
    submit.disabled = Boolean(operation || originalContrast == null || !contrast.validity.valid ||
      contrast.valueAsNumber === originalContrast);
    history.disabled = Boolean(operation);
  }

  async function runTask(action) {
    if (operation || !source) return;
    const controller = new AbortController();
    operation = controller;
    refreshControls();
    try {
      await action(controller.signal);
    } catch (error) {
      if (!controller.signal.aborted) notice(error.message);
    } finally {
      if (operation === controller) {
        operation = null;
        refreshControls();
      }
    }
  }

  async function loadHistory(signal, latest) {
    const response = await request(source.path + "/diagnostic-runs", {signal});
    if (signal.aborted) return;
    if (originalContrast == null) {
      originalContrast = response.original_contrast;
      contrast.value = originalContrast === 1 ? 2 : Math.max(1, originalContrast - 4);
      el("diagnostic-baseline").textContent = "Original contrast " + originalContrast +
        ". Lower values include fainter marks.";
    }
    history.replaceChildren(...response.runs.map((run) => new Option(
      "Contrast " + run.min_local_contrast + " · " + run.status, run.id,
    )));
    if (latest) history.value = latest;
    el("diagnostic-history").hidden = !response.runs.length;
    loaded = true;
  }

  function renderWord() {
    if (!result) return;
    const word = source.words[Number(words.value)];
    const rerun = word && matchingRegion(word.box, result.words);
    for (const [view, region] of [["original", word], ["rerun", rerun]]) {
      cropMask("diagnostic-" + view + "-mask", result.masks[view], word?.box);
      el("diagnostic-" + view + "-word").textContent = !word ? ""
        : region ? (region.text || "Unmatched region") + " · " + region.status : "No matched region at these coordinates.";
    }
  }

  function renderSpecimen() {
    if (!result) return;
    for (const view of views) {
      const font = result.report[view].specimen_font;
      el("diagnostic-" + view + "-specimen").textContent = font.available ? text.value : font.reason;
    }
  }

  async function displayRun(path, signal) {
    clearComparison();
    let job;
    do {
      job = await request(path, {signal});
      if (signal.aborted) return;
      if (job.status === "failed") throw new Error(job.error);
      if (job.status === "succeeded") break;
      notice(job.status === "queued" ? "Rerun queued…" : "Rebuilding mask and glyphs…");
      await wait();
    } while (!signal.aborted);
    if (signal.aborted) return;
    notice("Loading the comparison…");
    const base = source.path + "/diagnostic-runs/" + job.id;
    const report = job.result.report;
    const [originalMask, rerunMask, ...loadedFaces] = await Promise.all([
      loadMask(source.path + "/assets/mask"), loadMask(base + "/assets/mask"),
      ...views.map((view) => report[view].specimen_font.available
        ? new FontFace("Diagnostic-" + job.id + "-" + view, "url(" + base + "/assets/" + view + ".woff2)").load()
        : null),
    ]);
    if (signal.aborted) return;
    result = {...job.result, masks: {original: originalMask, rerun: rerunMask}};
    for (const [index, view] of views.entries()) {
      const summary = report[view];
      const timing = summary.timings_ms;
      const maskMs = timing.ink_mask;
      el("diagnostic-" + view + "-summary").textContent =
        summary.selected_glyphs + " glyphs · " + (summary.ink_fraction * 100).toFixed(2) + "% ink · " +
        (Number.isFinite(maskMs) ? "Mask " + Math.round(maskMs) + " ms · " : "") +
        "Match " + Math.round(timing.match) + " ms";
      const specimen = el("diagnostic-" + view + "-specimen");
      const face = loadedFaces[index];
      if (face) {
        document.fonts.add(face);
        faces.push(face);
      }
      specimen.style.fontFamily = face ? '"' + face.family + '", sans-serif' : "";
      specimen.style.lineHeight = face ? summary.specimen_font.line_height_units / 1000 : "";
    }
    const link = el("diagnostic-report");
    link.href = base + "/report";
    link.download = "yoinkfont-diagnostics.json";
    renderWord();
    renderSpecimen();
    comparison.hidden = false;
    notice("Comparing original contrast " + report.setting.original + " with " + report.setting.rerun + ".");
    await loadHistory(signal, job.id);
  }

  section.addEventListener("toggle", () => {
    if (section.open && !loaded) runTask(async (signal) => {
      await loadHistory(signal);
      if (!signal.aborted && history.value) await displayRun("/v1/jobs/" + history.value, signal);
    });
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (submit.disabled) return;
    runTask(async (signal) => {
      notice("Submitting rerun…");
      const next = await request(source.path + "/diagnostic-runs", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({revision: getRevision(), min_local_contrast: contrast.valueAsNumber}), signal,
      });
      if (!signal.aborted) await displayRun(next.status_url, signal);
    });
  });
  contrast.addEventListener("input", refreshControls);
  history.addEventListener("change", () => runTask((signal) => displayRun("/v1/jobs/" + history.value, signal)));
  words.addEventListener("change", renderWord);
  text.addEventListener("input", renderSpecimen);

  function reset() {
    operation?.abort();
    operation = null;
    source = null;
    originalContrast = null;
    loaded = false;
    history.replaceChildren();
    el("diagnostic-history").hidden = section.hidden = true;
    section.open = false;
    el("diagnostic-baseline").textContent = "";
    notice("");
    clearComparison();
    refreshControls();
  }

  return {
    reset,
    setSource(project, extraction, specimen) {
      reset();
      source = {path: "/v1/projects/" + project, words: extraction.words};
      words.replaceChildren(...extraction.words.map((word, index) => new Option(
        (word.text || "Unmatched region") + " · region " + (index + 1), index,
      )));
      words.disabled = !extraction.words.length;
      text.value = specimen;
      section.hidden = false;
    },
  };
}
