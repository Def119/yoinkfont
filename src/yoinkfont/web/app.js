import {drawMetricsPreview} from "./metrics-preview.js";
import {createGlyphDrawing} from "./glyph-drawing.js";
import {createFontSettingsEditor} from "./font-settings.js";
import {createDiagnosticReruns} from "./diagnostic-reruns.js";
import {mountWorkspaceTabs} from "./workspace-tabs.bundle.js";
import {positionBox, renderRunDetails, showWordBoxes} from "./run-inspection.js";

const el = (id) => document.getElementById(id);
let prompt;
let project;
let page;
let report;
let faces = [];
let automaticFace;
let sourceAvailable = false;
let sourceExpiryTimer;
let cropPreview;
let revision = 0;
let inspectedCrop;
let inspectedSlot;
let inspectedJoin;
let inspectedRegion;
let outlineRequest;
let replacementImageUrl;
let replacementPreviewRequest;
let savingCrop = false;
let compiling = false;
let uploadAttempt;
let metricsPreviewTimer;
let metricsPreviewRequest;
const cropEdges = ["crop-left", "crop-top", "crop-right", "crop-bottom"];
const kerningExamples = [
  "Today Ta Tc Te Tp Tq Tb Tk Tl",
  "felt fa fc fe fo fp fq fb fl",
  "road ra rc re ro rp rq rb rl",
  "Ia Ic Ie Io Ip Iq Ib Il",
  "LT LV LW LY Lv Lw La Lo",
  "Pack Pa Pc Pe Po Pp Pq P.",
  "quiet qu qa qe qo qp ql qy",
  "Fa Fe Fo F. Va Ve Vo Wa Wo Ya Yo",
];
const capitalExamples = ["Ll Hh Tt Ii Mm Bb Kk", "Oo Cc Aa Qq Jj", "Lake lake Today today"];
const drawing = createGlyphDrawing(el("glyph-drawing"), refreshReplacementActions);
const fontSettings = createFontSettingsEditor(() => ({project, revision}), saveFontSettings);
const diagnostics = createDiagnosticReruns(request, () => revision);

function disableCropActions(disabled) {
  for (const button of el("crop-actions").querySelectorAll("button")) button.disabled = disabled;
  el("keep-joined").disabled = disabled;
  el("inspection-mode").disabled = disabled;
  el("replace-glyph").disabled = disabled;
  el("crop-fields").disabled = el("metric-fields").disabled = el("replacement-fields").disabled = disabled;
  fontSettings.setLocked(disabled);
}

const renderWorkspaceTabs = mountWorkspaceTabs(el("workspace-tabs"), navigateWorkspace);

function navigateWorkspace(section) {
  if (location.hash === "#" + section) return;
  history.pushState(null, "", "#" + section);
  showWorkspace();
  window.scrollTo(0, 0);
}

function showWorkspace() {
  const sections = ["capture", "inspect", "specimen"];
  const fragment = location.hash.slice(1);
  const selected = sections.includes(fragment) ? fragment
    : new URLSearchParams(location.search).has("project") ? "inspect" : "capture";
  renderWorkspaceTabs(selected);
}

function notice(message, error = false, tone = error ? "error" : "neutral") {
  el("status").textContent = message;
  el("status").hidden = !message;
  el("status").dataset.tone = tone;
  el("status").classList.toggle("error", error);
}

async function request(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(typeof data.detail === "string" ? data.detail : "The request could not be completed.");
  }
  if (response.status === 204) return null;
  return response.json();
}

const asset = (name) => "/v1/projects/" + project + "/assets/" + name;

async function poll(path, label) {
  const activeProject = project;
  while (activeProject === project) {
    const job = await request(path);
    if (job.status === "succeeded") return job;
    if (job.status === "failed") throw new Error(job.error);
    notice(label + (job.status === "queued" ? " queued." : " in progress…"));
    await new Promise((resolve) => setTimeout(resolve, 400));
  }
  throw new Error("The selected run changed.");
}

function clearFont(message = "") {
  report = null;
  faces.forEach((face) => document.fonts.delete(face));
  faces = [];
  automaticFace = null;
  el("automatic-panel").hidden = el("compare-automatic").hidden = el("automatic-status").hidden = true;
  el("compare-automatic").setAttribute("aria-expanded", "false");
  el("compare-automatic").textContent = "Compare automatic";
  el("compare-automatic").disabled = false;
  el("downloads").replaceChildren();
  el("downloads").hidden = el("font-panes").hidden = true;
  el("specimen-empty").hidden = Boolean(message);
  el("font-status").textContent = message;
  refreshKerningExamples();
  if (page) renderRunDetails(page, revision, prompt);
}

function reset() {
  page = null;
  revision = 0;
  sourceAvailable = false;
  fontSettings.setAvailable([]);
  fontSettings.setSaved({});
  el("specimen-kerning").checked = true;
  el("specimen-alternates").checked = true;
  el("specimen-ligatures").checked = true;
  clearTimeout(sourceExpiryTimer);
  el("source-retention").hidden = true;
  clearFont();
  for (const id of ["matches", "mask", "timings"]) el(id).hidden = true;
  resetInspection();
  hideSelection();
  el("source").hidden = false;
  el("source-empty").hidden = true;
  el("mask-empty").hidden = false;
  el("mask-empty").textContent = "The processed ink will appear here.";
  el("mask").removeAttribute("src");
  el("source").src = "/v1/sample";
  el("source").alt = "Generated print sample";
  el("dimensions").textContent = "";
  el("compile").disabled = el("view").disabled = true;
}

function showUnavailableSource(removed) {
  sourceAvailable = false;
  fontSettings.setAvailable([]);
  page = null;
  refreshKerningExamples();
  hideSelection();
  for (const id of ["source", "mask"]) {
    el(id).hidden = true;
    el(id).removeAttribute("src");
  }
  el("crop").width = 0;
  el("source-empty").hidden = el("mask-empty").hidden = false;
  el("mask-empty").textContent = "The ink mask is unavailable.";
  el("matches").hidden = el("timings").hidden = true;
  resetInspection();
  el("dimensions").textContent = "";
  el("compile").disabled = el("view").disabled = true;
  notice(removed ? "The source photo was removed." : "The source photo has expired.", false, "warning");
}

function showSourceRetention(state) {
  clearTimeout(sourceExpiryTimer);
  const retention = el("source-retention");
  retention.hidden = false;
  sourceAvailable = state.source_available;
  if (state.deleted_source) {
    retention.textContent = "Source photo and ink mask removed.";
    showUnavailableSource(true);
    return;
  }

  const expiry = new Date(state.expires * 1000);
  const time = document.createElement("time");
  time.dateTime = expiry.toISOString();
  time.textContent = new Intl.DateTimeFormat(undefined, {
    year: "numeric", month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
    timeZoneName: "short"
  }).format(expiry);

  const expire = () => {
    retention.replaceChildren("Source photo and ink mask expired on ", time, ".");
    showUnavailableSource(false);
  };
  if (sourceAvailable) {
    retention.replaceChildren("Source photo and ink mask expire on ", time, ".");
    // The service assigns a 24-hour source lifetime, within the browser timer range.
    sourceExpiryTimer = setTimeout(() => {
      expire();
      request("/v1/projects/" + state.id).then(restorePublishedFont).catch((error) => {
        if (project === state.id) notice(error.message, true);
      });
    }, Math.max(0, expiry.getTime() - Date.now()));
  } else {
    expire();
  }
}

function hidePageOverlays() {
  for (const name of ["source", "mask"]) {
    el(name + "-box").hidden = el(name + "-baseline").hidden = el(name + "-cut").hidden = true;
  }
}

function resetInspection() {
  diagnostics.reset();
  el("inspection-controls").hidden = el("run-details").hidden = true;
  el("inspection-mode").value = "reviewed";
  el("inspect-word-boxes").checked = false;
  showWordBoxes([], null, false);
}

function inspectingAutomatic() {
  return el("inspection-mode").value === "automatic";
}

function inspectionExtraction() {
  return inspectingAutomatic() ? page.automaticExtraction : page.extraction;
}

function hideSelection() {
  cancelMetricsPreview();
  replacementPreviewRequest?.abort();
  closeReplacementEditor();
  hidePageOverlays();
  for (const button of el("matches").querySelectorAll("button[aria-pressed=true]")) {
    button.setAttribute("aria-pressed", "false");
  }
  cropPreview = null;
  inspectedSlot = inspectedCrop = null;
  inspectedJoin = null;
  inspectedRegion = null;
  outlineRequest?.abort();
  el("selection-geometry").hidden = el("inspection-outline").hidden = true;
  el("joined-actions").hidden = el("joined-status").hidden = true;
  el("crop-actions").hidden = el("crop-editor").hidden = el("metrics-editor").hidden = true;
  el("crop").hidden = el("replacement-outline").hidden = el("replacement-actions").hidden = true;
  el("candidates").replaceChildren();
  el("excluded-candidates").replaceChildren();
  el("excluded-crops").hidden = true;
  el("excluded-crops").open = false;
}

function showBox(box, description, selectedButton, {baseline, cut, magnify = false} = {}) {
  for (const name of ["source", "mask"]) {
    const overlay = el(name + "-box");
    positionBox(overlay, box, page);
    overlay.hidden = false;
    const guide = el(name + "-baseline");
    guide.hidden = baseline === undefined;
    guide.style.left = overlay.style.left;
    guide.style.width = overlay.style.width;
    if (baseline !== undefined) guide.style.top = (100 * baseline / page.height) + "%";
    const cutGuide = el(name + "-cut");
    cutGuide.hidden = !cut;
    if (cut) {
      cutGuide.style.left = (100 * cut.x / page.width) + "%";
      cutGuide.style.top = overlay.style.top;
      cutGuide.style.height = overlay.style.height;
    }
  }
  el("selection").textContent = description;
  el("selection-geometry").textContent = "Page bounds (px) " + box.join(", ") +
    (baseline === undefined ? "" : " · Baseline row " + baseline) +
    (cut ? " · Proposed cut column " + cut.x : "");
  el("selection-geometry").hidden = false;
  selectedButton.parentElement.querySelectorAll("button[aria-pressed=true]").forEach(
    (button) => button.setAttribute("aria-pressed", "false"));
  selectedButton.setAttribute("aria-pressed", "true");
  cropPreview = magnify ? {box, cut} : null;
  drawCrop();
}

function drawCrop() {
  const mask = el("mask");
  const canvas = el("crop");
  canvas.hidden = true;
  if (!cropPreview || !mask.complete || !mask.naturalWidth ||
      !el("metrics-editor").hidden || !el("replacement-editor").hidden) return;
  const {box, cut} = cropPreview;
  const [x, y, right, bottom] = box;
  const w = right - x;
  const h = bottom - y;
  const ratio = Math.min(6, (cut ? 280 : 140) / Math.max(w, h));
  canvas.width = Math.max(1, Math.round(w * ratio));
  canvas.height = Math.max(1, Math.round(h * ratio));
  const context = canvas.getContext("2d");
  context.imageSmoothingEnabled = false;
  context.drawImage(mask, x, y, w, h, 0, 0, canvas.width, canvas.height);
  if (cut) {
    const markX = (cut.x - x) * canvas.width / w;
    context.strokeStyle = getComputedStyle(canvas).getPropertyValue("--negative").trim();
    context.beginPath();
    context.setLineDash([4, 4]);
    context.moveTo(markX, 0);
    context.lineTo(markX, canvas.height);
    context.stroke();
    context.beginPath();
    context.setLineDash([]);
    context.lineWidth = 2;
    context.moveTo(markX, (cut.top - y) * canvas.height / h);
    context.lineTo(markX, (cut.bottom - y) * canvas.height / h);
    context.stroke();
  }
  canvas.setAttribute("aria-label", cut ? "Magnified word with proposed cut" : "Magnified ink crop");
  canvas.hidden = false;
}

function inspectGlyph(slot, candidate, button) {
  cancelMetricsPreview();
  replacementPreviewRequest?.abort();
  closeReplacementEditor();
  const words = inspectionExtraction().words;
  const word = words[candidate.word_id];
  const selected = candidate.id === slot.selected;
  const excluded = slot.excluded_candidates?.some((item) => item.id === candidate.id);
  let description = candidate.replacement
    ? slot.character + " · " + (candidate.replacement === "image" ? "uploaded replacement" : "drawn replacement")
    : slot.character + " in “" + word.text + "”";
  if (selected) {
    description += inspectingAutomatic() ? " · automatically selected" : " · selected for export";
    if (candidate.review_reason) description += " · " + candidate.review_reason;
  } else if (excluded) {
    description += " · excluded crop";
  } else if (slot.alternates?.includes(candidate.id)) {
    description += " · distinct alternate";
  } else if (candidate.duplicate_of) {
    const similar = [...slot.candidates, ...(slot.excluded_candidates || [])]
      .find((item) => item.id === candidate.duplicate_of);
    const source = words[similar.word_id];
    description += " · similar shape to the crop in “" + source.text + "”";
  } else if (candidate.review_reason) {
    description += " · " + candidate.review_reason;
  }
  if (candidate.automatic_box) description += " · adjusted crop";
  if (candidate.metrics) description += " · adjusted metrics";
  for (const active of el("matches").querySelectorAll(
    "#candidates [aria-pressed=true], #excluded-candidates [aria-pressed=true]"
  )) active.setAttribute("aria-pressed", "false");
  el("crop-editor").hidden = el("metrics-editor").hidden = true;
  el("replacement-outline").hidden = true;
  if (candidate.replacement) {
    hidePageOverlays();
    cropPreview = null;
    el("crop").hidden = el("selection-geometry").hidden = true;
    el("selection").textContent = description;
    button.setAttribute("aria-pressed", "true");
    if (!excluded) showReplacementOutline(slot, candidate);
  } else {
    showBox(candidate.box, description, button, {baseline: candidate.baseline, magnify: true});
  }
  inspectedSlot = slot;
  inspectedCrop = {slot, candidate, button, description};
  el("inspection-outline").hidden = Boolean(candidate.replacement);
  showInspectionOutline();
  if (inspectingAutomatic()) return;
  el("crop-actions").hidden = el("replacement-actions").hidden = false;
  el("adjust-crop").hidden = Boolean(excluded || candidate.replacement);
  el("adjust-metrics").hidden = Boolean(excluded);
  el("use-crop").hidden = el("exclude-crop").hidden = selected || Boolean(excluded);
  el("restore-crop").hidden = !excluded;
  for (const [id, verb] of [["use-crop", "Use this"], ["exclude-crop", "Exclude"], ["restore-crop", "Restore"]]) {
    el(id).textContent = verb + (candidate.replacement ? " glyph" : " crop");
  }
  disableCropActions(savingCrop || compiling);
}

async function showInspectionOutline() {
  outlineRequest?.abort();
  const panel = el("inspection-outline");
  const canvas = el("inspection-outline-canvas");
  const status = el("inspection-outline-status");
  canvas.hidden = true;
  status.textContent = "";
  if (panel.hidden || !panel.open || !inspectedCrop) return;
  const {slot, candidate} = inspectedCrop;
  const controller = new AbortController();
  outlineRequest = controller;
  status.textContent = "Tracing outline…";
  const query = new URLSearchParams({candidate_id: candidate.id, revision, automatic: inspectingAutomatic()});
  try {
    const path = "/v1/projects/" + project + "/glyphs/" + slot.character.codePointAt(0) + "/outline?" + query;
    const outline = await request(path, {signal: controller.signal});
    if (controller.signal.aborted) return;
    drawMetricsPreview(canvas, {draft: outline});
    canvas.hidden = false;
    status.textContent = "Advance " + outline.advance + " font units";
  } catch (error) {
    if (!controller.signal.aborted) status.textContent = error.message;
  }
}

async function showReplacementOutline(slot, candidate) {
  const controller = new AbortController();
  replacementPreviewRequest = controller;
  try {
    const preview = await requestMetricsPreview(slot, candidate, candidate.metrics || {}, controller.signal);
    if (controller.signal.aborted) return;
    const canvas = el("replacement-outline");
    drawMetricsPreview(canvas, preview);
    canvas.hidden = false;
  } catch (error) {
    if (!controller.signal.aborted) notice(error.message, true);
  }
}

function showSourceView() {
  const view = el("view").value;
  const source = el("source");
  source.src = asset(view);
  source.alt = view === "normalized" ? "Normalized page with even lighting"
    : page.perspective_corrected || page.deskew_angle_deg
      ? "Uploaded page with geometry corrected" : "Uploaded page, oriented and scaled";
}

function token(parent, label, warning, action) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = label;
  button.classList.toggle("needs-review", warning);
  button.setAttribute("aria-pressed", "false");
  button.addEventListener("click", () => action(button));
  parent.append(button);
  return button;
}

function showLetterSlots({glyphs, words}, ready, focusCharacter, focusCandidate) {
  const review = el("review-slots");
  const other = el("other-slots");
  review.replaceChildren();
  other.replaceChildren();
  let focusButton;

  function candidateLabel(candidate) {
    if (candidate.replacement) return candidate.replacement === "image" ? "Uploaded glyph" : "Drawn glyph";
    const word = words[candidate.word_id];
    return word.text + " · " + (word.id + 1);
  }

  function addSlot(parent, slot, status) {
    const label = slot.character + (status ? " · " + status : "");
    const slotButton = token(parent, label, !slot.selected || Boolean(status), (button) => {
      hideSelection();
      inspectedSlot = slot;
      el("replacement-actions").hidden = inspectingAutomatic();
      if (!slot.selected) {
        button.setAttribute("aria-pressed", "true");
        el("selection").textContent = "No usable crop for “" + slot.character + "”.";
        return;
      }
      inspectGlyph(slot, slot.candidates.find((candidate) => candidate.id === slot.selected), button);
      if (slot.candidates.length > 1) {
        for (const candidate of slot.candidates) {
          let detail = candidate.review_reason ? " · flagged"
            : slot.alternates?.includes(candidate.id) ? " · alternate" : "";
          if (candidate.id === slot.automatic_selected && slot.selected !== candidate.id) {
            detail += " · automatic crop";
          }
          const choice = token(el("candidates"), candidateLabel(candidate) + detail,
            Boolean(candidate.review_reason), (choice) => inspectGlyph(slot, candidate, choice));
          if (slot.character === focusCharacter && candidate.id === focusCandidate) choice.click();
        }
      }
      for (const candidate of slot.excluded_candidates || []) {
        token(el("excluded-candidates"), candidateLabel(candidate), false,
          (choice) => inspectGlyph(slot, candidate, choice));
      }
      el("excluded-crops").hidden = !el("excluded-candidates").childElementCount;
    });
    if (slot.character === focusCharacter) focusButton = slotButton;
  }

  if (ready) {
    for (const slot of glyphs.filter((slot) => !slot.selected)) addSlot(review, slot, "missing");
  }
  for (const slot of glyphs) {
    if (ready && !slot.selected) continue;
    if (slot.candidates.some((candidate) => candidate.review_reason)) {
      addSlot(review, slot, "flagged crop");
    } else {
      addSlot(other, slot);
    }
  }
  el("letter-review").hidden = !review.childElementCount;
  el("letter-list").hidden = !other.childElementCount;
  el("letter-list-title").textContent = review.childElementCount ? "Other letters" : "Letters";
  if (focusButton) {
    focusButton.focus({preventScroll: true});
    focusButton.click();
  }
}

function inspectWord(word, button) {
  hideSelection();
  inspectedRegion = {kind: "word", id: word.id};
  const cut = word.proposed_cut;
  const crop = page.joinedCrops[word.id];
  const settings = fontSettings.getSaved();
  const kept = !inspectingAutomatic() && crop && settings.ligatures?.[crop.pair] === word.id;
  let description = (word.text || "Unmatched region") + " · " + word.status;
  if (cut) {
    const offset = cut.after_index;
    description += kept ? " · keeping “" + crop.pair + "” joined"
      : " · proposed cut between “" + word.text[offset] + "” and “" + word.text[offset + 1] + "”";
  } else if (word.reason) {
    description += " · " + word.reason;
  }
  const line = inspectionExtraction().lines.find(({box}) => box[1] <= word.box[1] && word.box[3] <= box[3]);
  showBox(crop?.box || word.box, description, button, {
    baseline: kept ? crop.baseline : line?.baseline, cut: kept ? undefined : cut, magnify: Boolean(cut),
  });
  if (!crop || inspectingAutomatic()) return;
  const selected = new Set(page.extraction.glyphs.filter((slot) => slot.selected).map((slot) => slot.character));
  inspectedJoin = {word, button, crop, kept};
  el("keep-joined").textContent = (kept ? "Remove joined " : "Keep joined ") + crop.pair;
  el("keep-joined").disabled = savingCrop || compiling;
  el("joined-actions").hidden = !kept && ![...crop.pair].every((char) => selected.has(char));
  el("joined-status").textContent = el("joined-actions").hidden
    ? "Select a separate crop for each letter to keep this join."
    : kept ? "This pair appears joined when ligatures are enabled."
      : "Use this connected ink whenever you type “" + crop.pair + "”.";
  el("joined-status").hidden = false;
}

async function saveJoinedPair() {
  if (!inspectedJoin || savingCrop || compiling) return;
  const {word, button, crop, kept} = inspectedJoin;
  const settings = fontSettings.getSaved();
  const ligatures = {...settings.ligatures};
  if (kept) delete ligatures[crop.pair];
  else ligatures[crop.pair] = word.id;
  try {
    fontSettings.setSaved(await saveFontSettings({...settings, ligatures}));
    refreshKerningExamples();
    if (inspectedJoin?.word === word) inspectWord(word, button);
    notice((kept ? "Removed joined " : "Saved joined ") + crop.pair + ". Compile the font to see the change.");
  } catch (error) {
    notice(error.message, true);
  }
}

function showRun(job, reviewed) {
  let upload;
  try {
    const measured = sessionStorage.getItem("yoinkfont-upload:" + job.project);
    if (measured !== null) upload = Number(measured);
  } catch {
    // Browser storage can be disabled.
  }
  page = {...job.result, extraction: reviewed, automaticExtraction: job.result.extraction,
    joinedCrops: reviewed.joined_crops || {},
    inspectionTimings: {upload, queue: Math.max(0, (job.started - job.queued) * 1000),
      extraction_job: (job.finished - job.started) * 1000,
      ...job.result.timings_ms, extract: job.result.extraction.elapsed_ms}};
  el("view").value = "original";
  el("view").options[0].textContent = page.perspective_corrected || page.deskew_angle_deg
    ? "Aligned photo" : "Photo";
  showSourceView();
  el("mask").src = asset("mask");
  el("mask").hidden = el("matches").hidden = el("timings").hidden = false;
  el("inspection-controls").hidden = el("run-details").hidden = false;
  el("mask-empty").hidden = true;
  el("view").disabled = false;
  const geometry = [page.width + " × " + page.height + " px"];
  if (page.perspective_corrected) geometry.push("Perspective corrected");
  if (page.deskew_angle_deg) geometry.push("Deskew " + page.deskew_angle_deg + "°");
  el("dimensions").textContent = geometry.join(" · ");
  el("inspect").style.setProperty("--page-ratio", page.width / page.height);
  renderRunDetails(page, revision, prompt);
  const characters = reviewed.glyphs.filter((slot) => slot.selected).map((slot) => slot.character);
  el("compile").disabled = !characters.length;
  fontSettings.setAvailable(characters, reviewed);
  refreshKerningExamples();
  renderInspection();
  diagnostics.setSource(project, page.automaticExtraction, el("text").value);
  if (characters.length) {
    const warning = reviewed.warnings[0];
    notice(warning ? "Extraction complete with warnings. " + warning
      : "Extraction complete. Review the glyphs or open the specimen.", false, warning ? "warning" : "success");
  } else {
    const mismatch = reviewed.words.length !== reviewed.expected_words.length;
    const reason = mismatch
      ? "Found " + reviewed.words.length + " regions for " + reviewed.expected_words.length + " expected words. "
      : "The detected ink could not be matched to individual letters. ";
    notice("No letter matches for this page. " + reason +
      "Photograph the full prompt from above. For an angled shot, keep all four page corners visible against a darker background.", true);
  }
}

function renderInspection(character, region) {
  hideSelection();
  const extraction = inspectionExtraction();
  const ready = extraction.glyphs.filter((slot) => slot.selected).length;
  el("coverage").textContent = ready + " of " + extraction.glyphs.length + " character slots have candidates.";
  for (const id of ["lines", "words", "warnings"]) el(id).replaceChildren();
  el("selection").textContent = "Choose a line, word, or letter to locate it on the page.";
  let selectedRegion;
  extraction.lines.forEach((line, index) => {
    const button = token(el("lines"), "Line " + (index + 1), false, (button) => {
      hideSelection();
      inspectedRegion = {kind: "line", id: index};
      showBox(line.box, button.textContent, button, {baseline: line.baseline});
    });
    if (region?.kind === "line" && region.id === index) selectedRegion = button;
  });
  for (const word of extraction.words) {
    const button = token(el("words"), word.text ?? "Region " + (word.id + 1), word.status !== "proposed",
      (button) => inspectWord(word, button));
    if (region?.kind === "word" && region.id === word.id) selectedRegion = button;
  }
  showLetterSlots(extraction, ready, character);
  selectedRegion?.click();
  showWordBoxes(extraction.words, page, el("inspect-word-boxes").checked);
  if (extraction.warnings.length) {
    const heading = document.createElement("h3");
    heading.textContent = "Automatic extraction notes";
    el("warnings").append(heading);
  }
  for (const warning of extraction.warnings) {
    const paragraph = document.createElement("p");
    paragraph.textContent = warning;
    el("warnings").append(paragraph);
  }
}

function exampleLines(examples) {
  const available = report
    ? Object.keys(report.characters).filter((character) => report.characters[character] !== "missing")
    : page?.extraction.glyphs.filter((slot) => slot.selected).map((slot) => slot.character) || [];
  const characters = new Set(available);
  return examples.map((line) => line.split(" ").filter((word) =>
    [...word].every((character) => characters.has(character))).join(" ")).filter(Boolean);
}

function refreshKerningExamples() {
  el("kerning-examples").disabled = !exampleLines(kerningExamples).length;
  el("capital-examples").disabled = !exampleLines(capitalExamples).length;
  el("specimen-kerning-control").hidden =
    !page?.extraction.glyphs.some((slot) => slot.selected) && !Object.keys(report?.kerning || {}).length;
  el("specimen-alternates-control").hidden =
    !page?.extraction.glyphs.some((slot) => slot.candidates.length > 1) &&
    !Object.keys(report?.contextual_alternates || {}).length;
  el("specimen-ligatures-control").hidden =
    !Object.keys(report?.ligatures || fontSettings.getSaved().ligatures || {}).length;
}

function loadExamples(examples) {
  const lines = exampleLines(examples);
  if (!lines.length) return;
  el("text").value = lines.join("\n");
  el("text").rows = Math.max(2, Math.min(lines.length, 8));
  renderText();
  el("text").focus({preventScroll: true});
}

function renderText() {
  for (const id of ["render", "reference", "automatic", "font-draft"]) {
    const paragraph = el(id);
    paragraph.textContent = el("text").value;
    paragraph.style.fontSize = el("size").value + "px";
  }
  const kerning = el("specimen-kerning").checked ? "normal" : "none";
  el("render").style.fontKerning = el("font-draft").style.fontKerning = kerning;
  el("automatic").style.fontKerning = kerning;
  const alternates = '"calt" ' + (el("specimen-alternates").checked ? 1 : 0);
  const ligatures = '"liga" ' + (el("specimen-ligatures").checked ? 1 : 0);
  el("render").style.fontFeatureSettings = el("font-draft").style.fontFeatureSettings =
    alternates + ", " + ligatures;
  refreshKerningExamples();
  if (report) {
    const gaps = [...new Set([...el("text").value].filter(
      (char) => !/\s/.test(char) && !["extracted", "replaced"].includes(report.characters[char])))];
    const version = report.revision === revision ? "Revision " + revision
      : "Last compiled revision " + report.revision + " · saved revision " + revision;
    el("font-status").textContent = version + " · compiled in " + report.elapsed_ms + " ms · WOFF2 " +
      report.sizes.woff2 + " bytes" + (gaps.length ? " · Uses fallback for " + gaps.join(" ") : "");
  }
}

async function showFont(job, {allowEarlier = false} = {}) {
  if (job.project !== project || (job.revision !== revision && !allowEarlier)) return;
  const activeProject = project;
  const savedRevision = revision;
  const compiledRevision = job.revision;
  const result = job.result;
  const versioned = (name) => asset(name) + "?revision=" + compiledRevision;
  const extracted = new FontFace("Yoinkfont-" + project + "-" + compiledRevision,
    "url(" + versioned("woff2") + ")");
  const reference = result.reference ? new FontFace("Reference-" + project + "-" + compiledRevision,
    "url(" + versioned("reference") + ")") : null;
  await Promise.all(reference ? [extracted.load(), reference.load()] : [extracted.load()]);
  if (project !== activeProject || revision !== savedRevision) return;
  clearFont();
  report = {...result, revision: compiledRevision};
  if (page) renderRunDetails(page, revision, prompt, {
    compile_queue: (job.started - job.queued) * 1000,
    compile: (job.finished - job.started) * 1000,
  });
  document.fonts.add(extracted);
  faces.push(extracted);
  el("render").style.fontFamily = '"' + extracted.family + '", sans-serif';
  el("render").style.lineHeight = result.line_height_units ? result.line_height_units / 1000 : "";
  el("compiled-heading").textContent = compiledRevision ? "Reviewed font" : "Extracted font";
  el("compare-automatic").hidden = !compiledRevision;
  el("reference-panel").hidden = true;
  if (reference) {
    document.fonts.add(reference);
    faces.push(reference);
    el("reference").style.fontFamily = '"' + reference.family + '", sans-serif';
    el("reference").style.lineHeight = result.reference.line_height_units ? result.reference.line_height_units / 1000 : "";
    el("reference-panel").hidden = false;
  }
  el("font-panes").hidden = el("downloads").hidden = false;
  el("specimen-empty").hidden = true;
  el("downloads").replaceChildren();
  const fontFilename = "yoinkfont-" + activeProject.slice(0, 12);
  const css = '@font-face {\n  font-family: "' + report.family + '";\n  src: url("' + fontFilename +
    '.woff2") format("woff2");\n}\n';
  const files = {"ttf": versioned("ttf"), "woff2": versioned("woff2"),
    "json": "data:application/json," + encodeURIComponent(JSON.stringify(report, null, 2)),
    "css": "data:text/css," + encodeURIComponent(css)};
  for (const [ext, url] of Object.entries(files)) {
    const link = document.createElement("a");
    link.className = "download";
    link.textContent = ext === "json" ? "Coverage report" : ext.toUpperCase();
    link.href = url;
    link.download = (ext === "ttf" || ext === "woff2" ? fontFilename : "yoinkfont") + "." + ext;
    el("downloads").append(link);
  }
  renderText();
}

async function restorePublishedFont(state) {
  if (state.id !== project || sourceAvailable || !state.last_compiled ||
      report?.revision === state.last_compiled.revision) return;
  const job = await request("/v1/jobs/" + state.last_compiled.id);
  await showFont(job, {allowEarlier: true});
}

async function compareAutomatic() {
  const button = el("compare-automatic");
  const panel = el("automatic-panel");
  const status = el("automatic-status");
  const compiled = report;
  if (!compiled) return;
  if (!panel.hidden) {
    panel.hidden = true;
    button.setAttribute("aria-expanded", "false");
    button.textContent = "Compare automatic";
    return;
  }
  if (!automaticFace) {
    button.disabled = true;
    status.hidden = false;
    status.textContent = "Loading automatic font…";
    try {
      const response = await fetch(asset("automatic"));
      if (!response.ok) {
        const detail = await response.json().catch(() => ({}));
        throw new Error(detail.detail || "The automatic font could not be loaded.");
      }
      const face = new FontFace("Automatic-" + project, await response.arrayBuffer());
      await face.load();
      if (compiled !== report) return;
      automaticFace = face;
      document.fonts.add(face);
      faces.push(face);
      el("automatic").style.fontFamily = '"' + face.family + '", sans-serif';
      el("automatic").style.lineHeight = Number(response.headers.get("X-Yoinkfont-Line-Height")) / 1000 || "";
    } catch (error) {
      if (compiled === report) status.textContent = error.message;
      return;
    } finally {
      if (compiled === report) button.disabled = false;
    }
  }
  status.hidden = true;
  panel.hidden = false;
  button.setAttribute("aria-expanded", "true");
  button.textContent = "Hide automatic";
}

async function readProject() {
  const state = await request("/v1/projects/" + project);
  revision = state.revision;
  fontSettings.setSaved(state.font_settings || {});
  for (const input of el("footers").querySelectorAll("input")) {
    input.checked = state.footers.includes(input.value);
  }
  el("remove").hidden = false;
  showSourceRetention(state);
  if (!sourceAvailable) {
    await restorePublishedFont(state);
    return;
  }
  const extraction = state.jobs.find((job) => job.kind === "extract");
  const job = await poll("/v1/jobs/" + extraction.id, "Extraction");
  if (!sourceAvailable) return;
  const reviewed = await request("/v1/projects/" + project + "/glyphs");
  revision = reviewed.revision;
  if (!sourceAvailable) return;
  showRun(job, reviewed);
  const compiled = state.jobs.find((job) => job.kind === "compile");
  if (compiled && compiled.revision === revision) {
    await poll("/v1/jobs/" + compiled.id, "Compilation").then(showFont);
  }
}

async function saveFontSettings(settings) {
  if (!sourceAvailable || savingCrop || compiling) throw new Error("Wait for the current operation before saving.");
  savingCrop = true;
  disableCropActions(true);
  el("compile").disabled = el("sample").disabled = el("submit").disabled = el("remove").disabled = true;
  try {
    const edited = await request("/v1/projects/" + project + "/settings", {
      method: "PATCH", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({revision, settings}),
    });
    if (edited.revision !== revision) {
      revision = edited.revision;
      if (page) page.extraction.revision = revision;
      clearFont("Adjustments saved. Compile font to update the specimen and downloads.");
      showInspectionOutline();
    }
    return edited.font_settings;
  } finally {
    savingCrop = false;
    disableCropActions(false);
    el("compile").disabled = !sourceAvailable;
    el("sample").disabled = el("submit").disabled = el("remove").disabled = false;
  }
}

function cropError(message) {
  el("crop-error").textContent = message;
  el("crop-error").hidden = !message;
}

function updateCropPreview() {
  if (!inspectedCrop || el("crop-editor").hidden) return null;
  const {candidate, button, description} = inspectedCrop;
  const draft = cropEdges.map((id) => el(id).valueAsNumber);
  const [left, top, right, bottom] = draft;
  const valid = draft.every(Number.isInteger) &&
    0 <= left && left < right && right <= page.width &&
    0 <= top && top < bottom && bottom <= page.height;
  const changed = valid && (candidate.crop_baseline_pending ||
    draft.some((edge, index) => edge !== candidate.box[index]));
  cropError(valid ? "" : "Place all four crop edges inside the page.");
  el("save-bounds").disabled = !changed;
  showBox(valid ? draft : candidate.box, description + (changed ? " · crop preview" : ""), button,
    {baseline: candidate.baseline, magnify: true});
  return changed ? draft : null;
}

function prepareCropEditor() {
  if (!inspectedCrop || savingCrop || compiling) return;
  const {candidate} = inspectedCrop;
  for (const [index, id] of cropEdges.entries()) {
    el(id).value = candidate.box[index];
    el(id).max = index % 2 === 0 ? page.width : page.height;
  }
  el("crop-actions").hidden = true;
  el("replacement-actions").hidden = true;
  el("crop-editor").hidden = false;
  el("reset-bounds").hidden = !candidate.automatic_box;
  updateCropPreview();
  el("crop-left").focus({preventScroll: true});
}

function prepareMetricsEditor() {
  if (!inspectedCrop || savingCrop || compiling) return;
  const metrics = inspectedCrop.candidate.metrics || {};
  const fields = el("metric-fields").querySelectorAll("input");
  for (const field of fields) field.value = metrics[field.name] ?? field.defaultValue;
  replacementPreviewRequest?.abort();
  el("crop-actions").hidden = el("crop").hidden = el("replacement-actions").hidden = el("replacement-outline").hidden = true;
  el("metrics-editor").hidden = false;
  el("reset-metrics").hidden = !inspectedCrop.candidate.metrics;
  const canvas = el("glyph-metrics-preview");
  canvas.getContext("2d").clearRect(0, 0, canvas.width, canvas.height);
  scheduleMetricsPreview(0);
  fields[0].focus({preventScroll: true});
}

function readMetrics() {
  const fields = [...el("metric-fields").querySelectorAll("input")];
  if (fields.some((input) => !input.validity.valid)) return null;
  return Object.fromEntries(fields.map((input) => [input.name, input.valueAsNumber]));
}

function metricsError(message) {
  el("metrics-error").textContent = message;
  el("metrics-error").hidden = !message;
}

function cancelMetricsPreview() {
  clearTimeout(metricsPreviewTimer);
  metricsPreviewRequest?.abort();
}

function requestMetricsPreview(slot, candidate, metrics, signal) {
  const path = "/v1/projects/" + project + "/glyphs/" + slot.character.codePointAt(0) + "/metrics/preview";
  return request(path, {
    method: "POST", headers: {"Content-Type": "application/json"}, signal,
    body: JSON.stringify({candidate_id: candidate.id, revision, metrics}),
  });
}

function scheduleMetricsPreview(delay = 110) {
  if (!inspectedCrop || el("metrics-editor").hidden || savingCrop) return;
  cancelMetricsPreview();
  const metrics = readMetrics();
  const readout = el("metrics-readout");
  el("save-metrics").disabled = true;
  metricsError("");
  if (!metrics) {
    readout.textContent = "Enter valid values to update the preview.";
    return;
  }
  const {slot, candidate} = inspectedCrop;
  const controller = new AbortController();
  metricsPreviewRequest = controller;
  readout.textContent = "Updating preview…";
  metricsPreviewTimer = setTimeout(async () => {
    try {
      const preview = await requestMetricsPreview(slot, candidate, metrics, controller.signal);
      if (controller.signal.aborted) return;
      drawMetricsPreview(el("glyph-metrics-preview"), preview);
      const {draft, saved} = preview;
      readout.textContent = "Left " + draft.bounds[0] + " · Right " + (draft.advance - draft.bounds[2]) +
        " · Advance " + draft.advance + (saved && saved.path !== draft.path ? " · Saved outline in gray" : "");
      el("save-metrics").disabled = false;
    } catch (error) {
      if (controller.signal.aborted) return;
      readout.textContent = "Preview unavailable for these values.";
      metricsError(error.message);
    }
  }, delay);
}

function replacementError(message) {
  el("replacement-error").textContent = message;
  el("replacement-error").hidden = !message;
}

function refreshReplacementActions() {
  const uploadMode = el("replacement-method").value === "image";
  el("draw-replacement").hidden = uploadMode;
  el("upload-replacement").hidden = !uploadMode;
  el("undo-stroke").disabled = el("clear-drawing").disabled = !drawing.hasInk() || drawing.active();
  el("save-replacement").disabled = uploadMode ? !el("replacement-image").files.length
    : !drawing.hasInk() || drawing.active();
}

function updateReplacementImage() {
  if (replacementImageUrl) URL.revokeObjectURL(replacementImageUrl);
  const image = el("replacement-image-preview");
  const file = el("replacement-image").files[0];
  replacementImageUrl = file ? URL.createObjectURL(file) : null;
  if (file) image.src = replacementImageUrl;
  else image.removeAttribute("src");
  image.hidden = !file;
  replacementError("");
  refreshReplacementActions();
}

function closeReplacementEditor() {
  if (el("replacement-editor").hidden) return;
  el("replacement-editor").hidden = true;
  el("replacement-image").value = "";
  updateReplacementImage();
  drawing.clear();
}

function openReplacementEditor() {
  if (!inspectedSlot || savingCrop || compiling) return;
  replacementPreviewRequest?.abort();
  for (const id of ["crop-actions", "replacement-actions", "replacement-outline", "crop"]) el(id).hidden = true;
  el("replacement-title").textContent = "Replace “" + inspectedSlot.character + "”";
  el("replacement-method").value = "drawing";
  el("replacement-editor").hidden = false;
  drawing.clear();
  replacementError("");
  el("replacement-method").focus({preventScroll: true});
}

function applyGlyphEdit(reviewed, character, candidate) {
  const changed = reviewed.revision !== revision;
  revision = reviewed.revision;
  if (changed) {
    fontSettings.close();
    clearFont();
  }
  if (sourceAvailable) {
    page.extraction = reviewed;
    const characters = reviewed.glyphs.filter((slot) => slot.selected).map((slot) => slot.character);
    const count = characters.length;
    fontSettings.setAvailable(characters, reviewed);
    refreshKerningExamples();
    el("coverage").textContent = count + " of " + reviewed.glyphs.length + " character slots have candidates.";
    showLetterSlots(reviewed, count > 0, character, candidate);
  }
  return changed;
}

async function saveReplacement(event) {
  event.preventDefault();
  if (!inspectedSlot || !sourceAvailable || savingCrop || compiling || el("save-replacement").disabled) return;
  const {character} = inspectedSlot;
  const previousCompileState = el("compile").disabled;
  const body = new FormData();
  body.append("revision", revision);
  if (el("replacement-method").value === "image") {
    body.append("image", el("replacement-image").files[0]);
  } else {
    body.append("strokes", drawing.serialize());
  }
  let saved = false;
  savingCrop = true;
  replacementError("");
  disableCropActions(true);
  el("compile").disabled = el("sample").disabled = el("submit").disabled = el("remove").disabled = true;
  try {
    const reviewed = await request("/v1/projects/" + project + "/glyphs/" + character.codePointAt(0) + "/replace", {
      method: "PUT", body,
    });
    applyGlyphEdit(reviewed, character);
    saved = true;
    notice("Saved replacement for “" + character + "” in revision " + revision + ". Compile font to update the specimen.");
  } catch (error) {
    replacementError(error.message);
  } finally {
    savingCrop = false;
    disableCropActions(false);
    el("compile").disabled = !sourceAvailable || (!saved && previousCompileState);
    el("sample").disabled = el("submit").disabled = el("remove").disabled = false;
  }
}

async function editCandidate(method, {box, metrics} = {}) {
  if (!inspectedCrop || !sourceAvailable || savingCrop || compiling) return;
  const {slot, candidate} = inspectedCrop;
  const {character} = slot;
  const {id} = candidate;
  const recrop = box !== undefined;
  const adjustMetrics = metrics !== undefined;
  if (adjustMetrics) cancelMetricsPreview();
  const compileWasDisabled = el("compile").disabled;
  savingCrop = true;
  disableCropActions(true);
  el("compile").disabled = true;
  el("sample").disabled = el("submit").disabled = el("remove").disabled = true;
  let changed = false;
  try {
    let path = "/v1/projects/" + project + "/glyphs/" + character.codePointAt(0);
    const options = {method};
    if (method === "PATCH") {
      options.headers = {"Content-Type": "application/json"};
      const body = {candidate_id: id, revision};
      if (recrop) {
        path += "/crop";
        body.box = box;
      } else if (adjustMetrics) {
        path += "/metrics";
        body.metrics = metrics;
      }
      options.body = JSON.stringify(body);
    } else {
      path += "/alternates/" + encodeURIComponent(id) + "?revision=" + revision;
    }
    const reviewed = await request(path, options);
    changed = applyGlyphEdit(reviewed, character, recrop || adjustMetrics ? id : undefined);
    if (sourceAvailable) {
      const status = {PATCH: "Saved", DELETE: "Excluded", PUT: "Restored"}[method];
      const edit = adjustMetrics ? " metrics" : candidate.replacement ? " glyph" : " crop";
      notice(status + edit + " for “" + character + "” in revision " + revision + ". Compile font to update the preview.");
    }
  } catch (error) {
    notice(error.message, true);
    if (recrop && !el("crop-editor").hidden) cropError(error.message);
    if (adjustMetrics && !el("metrics-editor").hidden) {
      metricsError(error.message);
    }
  } finally {
    savingCrop = false;
    disableCropActions(false);
    el("compile").disabled = !sourceAvailable || (!changed && compileWasDisabled);
    el("sample").disabled = el("submit").disabled = el("remove").disabled = false;
  }
}

async function start(useSample) {
  const file = useSample ? null : el("photo").files[0];
  if (!useSample && !file) return notice("Select a photo first.", true);
  el("submit").disabled = el("sample").disabled = el("remove").hidden = true;
  project = null;
  history.replaceState(null, "", location.pathname);
  showWorkspace();
  reset();
  notice("Uploading page…");
  try {
    const footers = [...el("footers").querySelectorAll("input:checked")].map((input) => input.value).join(",");
    if (!uploadAttempt || uploadAttempt.file !== file || uploadAttempt.footers !== footers) {
      uploadAttempt = {key: crypto.randomUUID(), file, footers};
    }
    const data = new FormData();
    data.append("prompt_id", prompt.id);
    data.append("footers", footers);
    if (useSample) {
      const sample = await fetch("/v1/sample?footers=" + encodeURIComponent(footers));
      if (!sample.ok) throw new Error("Could not load the generated sample.");
      data.append("image", await sample.blob(), "generated-sample.png");
    } else {
      data.append("image", file);
    }
    const uploadStarted = performance.now();
    const created = await request("/v1/projects", {
      method: "POST", headers: {"Idempotency-Key": uploadAttempt.key}, body: data,
    });
    try {
      sessionStorage.setItem("yoinkfont-upload:" + created.project_id, String(performance.now() - uploadStarted));
    } catch {
      // A blocked timing write must not interrupt a successful upload.
    }
    uploadAttempt = null;
    project = created.project_id;
    history.replaceState(null, "", "?project=" + project + "#inspect");
    showWorkspace();
    window.scrollTo(0, 0);
    await readProject();
  } catch (error) {
    notice(error.message, true);
  } finally {
    el("submit").disabled = el("sample").disabled = false;
  }
}

el("upload").addEventListener("submit", (event) => { event.preventDefault(); start(false); });
window.addEventListener("hashchange", () => {
  showWorkspace();
  window.scrollTo(0, 0);
});
for (const link of document.querySelectorAll('.brand[href="#capture"], .workspace-next[href="#specimen"]')) {
  link.addEventListener("click", (event) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigateWorkspace(link.hash.slice(1));
  });
}
el("sample").addEventListener("click", () => start(true));
el("view").addEventListener("change", showSourceView);
el("inspection-mode").addEventListener("change", (event) => {
  if (page) {
    renderInspection(inspectedSlot?.character, inspectedRegion);
    event.currentTarget.focus({preventScroll: true});
  }
});
el("inspect-word-boxes").addEventListener("change", () => {
  if (page) showWordBoxes(inspectionExtraction().words, page, el("inspect-word-boxes").checked);
});
el("inspection-outline").addEventListener("toggle", showInspectionOutline);
el("mask").addEventListener("load", drawCrop);
el("keep-joined").addEventListener("click", saveJoinedPair);
el("adjust-crop").addEventListener("click", prepareCropEditor);
el("crop-editor").addEventListener("input", updateCropPreview);
el("crop-editor").addEventListener("submit", (event) => {
  event.preventDefault();
  const draft = updateCropPreview();
  if (draft) editCandidate("PATCH", {box: draft});
});
el("cancel-bounds").addEventListener("click", () => {
  const {slot, candidate, button} = inspectedCrop;
  inspectGlyph(slot, candidate, button);
  el("adjust-crop").focus({preventScroll: true});
});
el("reset-bounds").addEventListener("click", () => editCandidate("PATCH", {box: null}));
el("adjust-metrics").addEventListener("click", prepareMetricsEditor);
el("metrics-editor").addEventListener("input", () => scheduleMetricsPreview());
el("metrics-editor").addEventListener("submit", (event) => {
  event.preventDefault();
  const metrics = readMetrics();
  if (metrics && !el("save-metrics").disabled) editCandidate("PATCH", {metrics});
});
el("cancel-metrics").addEventListener("click", () => {
  const {slot, candidate, button} = inspectedCrop;
  inspectGlyph(slot, candidate, button);
  el("adjust-metrics").focus({preventScroll: true});
});
el("reset-metrics").addEventListener("click", () => editCandidate("PATCH", {metrics: null}));
el("use-crop").addEventListener("click", () => editCandidate("PATCH"));
el("exclude-crop").addEventListener("click", () => editCandidate("DELETE"));
el("restore-crop").addEventListener("click", () => editCandidate("PUT"));
el("replace-glyph").addEventListener("click", openReplacementEditor);
el("replacement-editor").addEventListener("submit", saveReplacement);
el("replacement-method").addEventListener("change", () => {
  replacementError("");
  refreshReplacementActions();
});
el("replacement-image").addEventListener("change", updateReplacementImage);
el("undo-stroke").addEventListener("click", drawing.undo);
el("clear-drawing").addEventListener("click", drawing.clear);
el("cancel-replacement").addEventListener("click", () => {
  closeReplacementEditor();
  if (inspectedCrop) {
    const {slot, candidate, button} = inspectedCrop;
    inspectGlyph(slot, candidate, button);
  } else {
    el("replacement-actions").hidden = false;
  }
  el("replace-glyph").focus({preventScroll: true});
});
el("text").addEventListener("input", renderText);
el("kerning-examples").addEventListener("click", () => loadExamples(kerningExamples));
el("capital-examples").addEventListener("click", () => loadExamples(capitalExamples));
el("full-character-set").addEventListener("click", () => {
  for (const input of el("footers").querySelectorAll("input")) input.checked = true;
});
el("size").addEventListener("change", renderText);
el("specimen-kerning").addEventListener("change", renderText);
el("specimen-alternates").addEventListener("change", renderText);
el("specimen-ligatures").addEventListener("change", renderText);
el("compare-automatic").addEventListener("click", compareAutomatic);
el("compile").addEventListener("click", async () => {
  if (compiling || savingCrop) return;
  compiling = true;
  disableCropActions(true);
  el("compile").disabled = el("sample").disabled = el("submit").disabled = el("remove").disabled = true;
  try {
    const job = await request("/v1/projects/" + project + "/compile?revision=" + revision, {method: "POST"});
    await poll(job.status_url, "Compilation").then(showFont);
    if (sourceAvailable) notice("Font compiled. Type a new sentence or download the files.", false, "success");
  } catch (error) {
    if (!report) el("font-status").textContent = error.message;
    notice(error.message, true);
    el("compile").disabled = !sourceAvailable;
  } finally {
    compiling = false;
    disableCropActions(false);
    el("sample").disabled = el("submit").disabled = el("remove").disabled = false;
  }
});
el("remove").addEventListener("click", async () => {
  if (!window.confirm("Delete this project and its files?")) return;
  try {
    await request("/v1/projects/" + project, {method: "DELETE"});
    project = null;
    history.replaceState(null, "", location.pathname);
    showWorkspace();
    reset();
    el("remove").hidden = true;
    notice("Project deleted.");
  } catch (error) { notice(error.message, true); }
});

showWorkspace();
try {
  [prompt] = await request("/v1/prompts");
  el("prompt").textContent = prompt.text;
  el("text").value = prompt.specimen + "\nToday I felt warm on a quiet road.";
  renderText();
  for (const footer of prompt.footers) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = footer.id;
    const name = document.createElement("strong");
    name.textContent = footer.id === "capitals" ? "Capitals" : "Digits and punctuation";
    label.append(input, " ", name, " ", footer.text);
    el("footers").append(label);
  }
  el("full-character-set").disabled = !prompt.footers.length;
  project = new URLSearchParams(location.search).get("project");
  if (project) await readProject();
} catch (error) {
  notice(error.message, true);
} finally {
  el("sample").disabled = el("submit").disabled = !prompt;
}
