const el = (id) => document.getElementById(id);

const parameterLabels = {
  max_long_edge_px: ["Maximum page edge", " px"],
  background_filter_px: ["Background filter window", " px"],
  background_blur_radius_px: ["Background blur radius", " px"],
  local_blur_radius_px: ["Local blur radius", " px"],
  ink_lightness_limit: ["Ink lightness upper limit", ""],
  min_local_contrast: ["Minimum local contrast", ""],
  ink_fraction_limits: ["Accepted ink coverage", ""],
  min_word_gap_px: ["Minimum word gap", " px"],
  word_gap_line_height_ratio: ["Word gap relative to line height", ""],
};

const stageLabels = {
  upload: "Upload request", extraction_job: "Extraction job",
  orientation: "Decode and resize", perspective: "Perspective", lighting: "Normalize",
  ink_mask: "Ink mask", deskew: "Deskew", encode: "Encode PNGs", extract: "Match glyphs",
  queue: "Extraction queue", compile_queue: "Compile queue", compile: "Compile job",
};

function definition(label, value) {
  const row = document.createElement("div");
  const term = document.createElement("dt");
  const data = document.createElement("dd");
  term.textContent = label;
  data.textContent = value;
  row.append(term, data);
  return row;
}

export function renderRunDetails(page, revision, prompt, compilation) {
  const metadata = [
    ["Project revision", revision],
    ["Prompt ID", page.prompt_id || prompt?.id || "Unavailable"],
    ["Engine version", page.engine_version || "Not recorded for this run"],
    ["Ink coverage", Number.isFinite(page.ink_fraction) ? (page.ink_fraction * 100).toFixed(2) + "%" : "Unavailable"],
  ];
  el("run-metadata").replaceChildren(...metadata.map(([key, value]) => definition(key, value)));

  const parameters = {...page.preprocessing_parameters, ...page.automaticExtraction.matching_parameters};
  const rows = Object.entries(parameterLabels).filter(([key]) => Object.hasOwn(parameters, key)).map(
    ([key, [label, unit]]) => {
      const value = parameters[key];
      const text = Array.isArray(value) ? value.map((limit) => (limit * 100) + "%").join(" to ")
        : Number(value.toFixed(3)) + unit;
      return definition(label, text);
    },
  );
  el("run-parameters").replaceChildren(...rows);
  el("run-parameters-empty").hidden = rows.length > 0;

  const timings = {...page.inspectionTimings, ...compilation};
  el("timings").replaceChildren(...Object.entries(timings).filter(([key, time]) =>
    stageLabels[key] && Number.isFinite(time),
  ).map(([key, time]) => definition(stageLabels[key], Math.round(time) + " ms")));
}

export function positionBox(element, box, {width, height}) {
  const [left, top, right, bottom] = box;
  element.style.left = (100 * left / width) + "%";
  element.style.top = (100 * top / height) + "%";
  element.style.width = (100 * (right - left) / width) + "%";
  element.style.height = (100 * (bottom - top) / height) + "%";
}

export function showWordBoxes(words, page, visible) {
  for (const surface of ["source", "mask"]) {
    const layer = el(surface + "-word-boxes");
    layer.hidden = !visible;
    if (!visible) continue;
    layer.replaceChildren(...words.map((word) => {
      const rectangle = document.createElement("span");
      rectangle.className = word.status === "proposed" ? "word-box" : "word-box needs-review";
      positionBox(rectangle, word.box, page);
      return rectangle;
    }));
  }
}
