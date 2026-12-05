import {createContextualEditor} from "./contextual-editor.js";

export function createFontSettingsEditor(getProject, saveSettings) {
  const open = document.getElementById("adjust-font");
  const editor = document.getElementById("font-settings-editor");
  const fields = document.getElementById("font-settings-fields");
  const inputs = [...fields.querySelectorAll("input[name]")];
  const save = document.getElementById("save-font-settings");
  const draft = document.getElementById("font-draft");
  const status = document.getElementById("font-draft-status");
  const alignCaps = document.getElementById("align-capitals");
  const capHeight = document.getElementById("cap-height");
  const capTools = document.getElementById("cap-height-tools");
  const capStatus = document.getElementById("cap-height-status");
  const kerningTools = document.getElementById("kerning-tools");
  const left = document.getElementById("kern-left");
  const right = document.getElementById("kern-right");
  const amount = document.getElementById("kern-amount");
  const resetPair = document.getElementById("reset-kern-pair");
  const pairList = document.getElementById("kern-pairs");
  const bundlePanel = document.getElementById("kern-bundle");
  const bundleLetter = document.getElementById("kern-bundle-letter");
  const bundleAmount = document.getElementById("kern-bundle-amount");
  const bundleList = document.getElementById("kern-bundle-pairs");
  const resetBundle = document.getElementById("reset-kern-bundle");
  const comparison = document.getElementById("kern-comparison");
  const samples = ["kern-off", "kern-on"].map((id) => document.getElementById(id));
  const appliedText = document.getElementById("kern-applied");
  const signed = new Intl.NumberFormat(undefined, {signDisplay: "exceptZero"});
  const defaults = {T: -80, f: -80, r: -80, I: -60, L: -60, P: -80, q: -160, F: -60, V: -60, W: -50, Y: -60};
  const exampleFollowers = {T: "o", f: "o", r: "o", L: "T", q: "u"};
  const pair = () => left.value + right.value;
  const contextual = createContextualEditor(() => schedule(0));
  let saved = {};
  let kerning = {};
  let appliedKerning = {};
  let bundleKerning = {};
  let bundleAmounts = {};
  let previewCurrent = false;
  let available = false;
  let timer;
  let pending;
  let face;

  function notice(message, error = false) {
    status.textContent = message;
    status.classList.toggle("error", error);
  }

  function write(settings) {
    for (const input of inputs) input.value = settings[input.name] ?? input.defaultValue;
    alignCaps.checked = settings.align_capitals ?? false;
    capHeight.value = settings.cap_height_units ?? "";
    capTools.hidden = !alignCaps.checked;
    kerning = {...settings.kerning};
    contextual.setRules(settings.contextual_alternates);
    bundleAmounts = {T: settings.t_kerning ?? 0, ...settings.kerning_bundles};
    readBundle();
    readPair();
  }

  function read() {
    if (inputs.some((input) => !input.validity.valid) || (!kerningTools.hidden && !amount.validity.valid) ||
        (!bundlePanel.hidden && !bundleAmount.validity.valid) ||
        (alignCaps.checked && !capHeight.validity.valid)) return null;
    const {T, ...kerning_bundles} = bundleAmounts;
    return {...Object.fromEntries(inputs.map((input) => [input.name, input.valueAsNumber])),
      align_capitals: alignCaps.checked,
      cap_height_units: capHeight.validity.valid && capHeight.value ? capHeight.valueAsNumber : null,
      t_kerning: T, kerning_bundles, kerning, contextual_alternates: contextual.rules(),
      ligatures: saved.ligatures || {}};
  }

  function readBundle() {
    bundleAmount.value = bundleAmounts[bundleLetter.value] ?? 0;
    resetBundle.disabled = bundleAmount.valueAsNumber === defaults[bundleLetter.value];
  }

  function readPair() {
    amount.value = kerning[pair()] ?? bundleKerning[left.value]?.[pair()] ?? 0;
    updatePairList();
  }

  function pairButton(key, value) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = key + " " + signed.format(value);
    button.setAttribute("aria-pressed", String(key === pair()));
    button.disabled = ![...left.options].some((option) => option.value === key[0]) ||
      ![...right.options].some((option) => option.value === key[1]);
    button.addEventListener("click", () => {
      [left.value, right.value] = key;
      changePair();
      amount.focus();
    });
    return button;
  }

  function updatePairList() {
    resetPair.disabled = !Object.hasOwn(kerning, pair());
    const overrides = Object.entries(kerning).sort(([a], [b]) => a.localeCompare(b));
    pairList.replaceChildren(...overrides.map(([key, value]) => pairButton(key, value)));
    pairList.hidden = !pairList.childElementCount;
  }

  function changePair() {
    if ([...bundleLetter.options].some((option) => option.value === left.value) && bundleLetter.value !== left.value) {
      bundleLetter.value = left.value;
      readBundle();
    }
    readPair();
    if (previewCurrent) {
      showPairComparison();
      return;
    }
    comparison.hidden = true;
    schedule(0);
  }

  function showPairComparison() {
    if (kerningTools.hidden) return;
    const selected = pair();
    const adjustment = appliedKerning[selected] ?? 0;
    const manual = Object.hasOwn(kerning, selected);
    for (const sample of samples) {
      sample.style.fontFamily = draft.style.fontFamily;
      sample.textContent = selected;
    }
    let source = "";
    if (manual) {
      source = adjustment === kerning[selected] ? " Pair override." : " Pair override limited by glyph metrics.";
    } else if (Object.hasOwn(bundleKerning[left.value] || {}, selected)) {
      const requested = bundleAmounts[left.value];
      if (requested) {
        source = adjustment === requested ? " From the " + left.value + " bundle." : " Bundle limited by shape or clearance.";
      }
    } else if (bundleAmounts[left.value]) {
      source = " Outside the " + left.value + " bundle.";
    }
    appliedText.textContent = "Applied " + signed.format(adjustment) + " units." + source;
    const group = bundleLetter.value;
    const pairs = Object.entries(bundleKerning[group] || {});
    if (group === "q") {
      const order = ["qu", "qp"];
      const rank = (key) => order.includes(key) ? order.indexOf(key) : order.length;
      pairs.sort(([a], [b]) => rank(a) - rank(b));
    }
    bundleList.replaceChildren(...pairs.map(([key, value]) => pairButton(key, value)));
    comparison.hidden = false;
  }

  function editPair() {
    if (!amount.validity.valid) return;
    if (amount.valueAsNumber || Object.hasOwn(bundleKerning[left.value] || {}, pair())) {
      kerning[pair()] = amount.valueAsNumber;
    } else {
      delete kerning[pair()];
    }
    updatePairList();
  }

  function sameAsSaved(settings) {
    const savedPairs = saved.kerning || {};
    const savedBundles = {T: saved.t_kerning, ...saved.kerning_bundles};
    const savedAlternates = saved.contextual_alternates || {};
    return inputs.every(({name, defaultValue}) => settings[name] === (saved[name] ?? Number(defaultValue))) &&
      settings.align_capitals === (saved.align_capitals ?? false) &&
      settings.cap_height_units === (saved.cap_height_units ?? null) &&
      Object.keys(defaults).every((key) => (bundleAmounts[key] ?? 0) === (savedBundles[key] ?? 0)) &&
      Object.keys(settings.kerning).length === Object.keys(savedPairs).length &&
      Object.entries(settings.kerning).every(([key, value]) => savedPairs[key] === value) &&
      Object.keys(settings.contextual_alternates).length === Object.keys(savedAlternates).length &&
      Object.entries(settings.contextual_alternates).every(([key, value]) => savedAlternates[key] === value);
  }

  function abortPreview() {
    clearTimeout(timer);
    pending?.abort();
  }

  function close() {
    abortPreview();
    previewCurrent = false;
    bundleKerning = {};
    bundleList.replaceChildren();
    if (face) document.fonts.delete(face);
    face = undefined;
    editor.hidden = draft.hidden = comparison.hidden = true;
    open.setAttribute("aria-expanded", "false");
  }

  function schedule(delay = 120) {
    abortPreview();
    previewCurrent = false;
    contextual.clearSuggestion();
    save.disabled = true;
    resetBundle.disabled = bundleAmount.valueAsNumber === defaults[bundleLetter.value];
    const settings = read();
    if (!settings) {
      notice("Enter a value within each field’s range.", true);
      if (!amount.validity.valid) appliedText.textContent = "Enter a value from −200 to 200.";
      if (!capHeight.validity.valid) capStatus.textContent = "Enter a guide from 400 to 1,600 units.";
      return;
    }
    const {project, revision} = getProject();
    const suggest_for = contextual.pairToCheck();
    const controller = new AbortController();
    pending = controller;
    notice("Updating preview…");
    if (settings.align_capitals) capStatus.textContent = "Checking the capital guide…";
    if (!kerningTools.hidden) appliedText.textContent = "Updating spacing…";
    timer = setTimeout(async () => {
      try {
        const response = await fetch("/v1/projects/" + project + "/settings/preview", {
          method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({revision, settings, suggest_for}), signal: controller.signal,
        });
        if (!response.ok) {
          const data = await response.json().catch(() => ({}));
          throw new Error(typeof data.detail === "string" ? data.detail : "Cannot preview these adjustments.");
        }
        const next = new FontFace("YoinkfontDraft", await response.arrayBuffer());
        await next.load();
        if (controller.signal.aborted) return;
        if (face) document.fonts.delete(face);
        face = next;
        document.fonts.add(face);
        draft.style.fontFamily = '"' + face.family + '", sans-serif';
        draft.style.lineHeight = Number(response.headers.get("X-Yoinkfont-Line-Height")) / 1000;
        draft.hidden = false;
        const limited = Number(response.headers.get("X-Yoinkfont-Weight-Limited"));
        notice(limited ? "Weight change reduced for " + limited + (limited === 1 ? " glyph." : " glyphs.") : "");
        appliedKerning = JSON.parse(response.headers.get("X-Yoinkfont-Kerning") || "{}");
        bundleKerning = JSON.parse(response.headers.get("X-Yoinkfont-Kerning-Bundles") || "{}");
        const caps = JSON.parse(response.headers.get("X-Yoinkfont-Cap-Alignment") || "{}");
        contextual.preview(draft.style.fontFamily,
          JSON.parse(response.headers.get("X-Yoinkfont-Contextual-Alternates") || "{}"), suggest_for,
          JSON.parse(response.headers.get("X-Yoinkfont-Contextual-Suggestion") || "null"));
        if (settings.align_capitals) {
          capStatus.textContent = caps.guide
            ? (settings.cap_height_units === null ? "Estimated guide " : "Guide ") + caps.guide + " units." +
              (caps.manual?.length ? " Manual scale kept for " + caps.manual.join(", ") + "." : "") +
              (caps.skipped?.length ? " Large changes skipped for " + caps.skipped.join(", ") + "." : "")
            : "Too few reliable capitals to estimate a guide. Enter a height to preview.";
        }
        readPair();
        previewCurrent = true;
        showPairComparison();
        save.disabled = sameAsSaved(settings) || (settings.align_capitals && !caps.guide);
      } catch (error) {
        if (!controller.signal.aborted) {
          notice(error.message, true);
          appliedText.textContent = "Spacing preview unavailable.";
          if (settings.align_capitals) capStatus.textContent = "Capital preview unavailable.";
        }
      }
    }, delay);
  }

  open.addEventListener("click", () => {
    if (!editor.hidden) {
      close();
      return;
    }
    write(saved);
    editor.hidden = false;
    open.setAttribute("aria-expanded", "true");
    schedule(0);
    inputs[0].focus({preventScroll: true});
  });
  editor.addEventListener("input", (event) => {
    if (contextual.contains(event.target)) return;
    if (event.target === left || event.target === right || event.target === bundleLetter) return;
    if (event.target === amount) editPair();
    if (event.target === alignCaps) capTools.hidden = !alignCaps.checked;
    if (event.target === bundleAmount && bundleAmount.validity.valid) {
      bundleAmounts[bundleLetter.value] = bundleAmount.valueAsNumber;
    }
    schedule();
  });
  left.addEventListener("change", changePair);
  right.addEventListener("change", changePair);
  bundleLetter.addEventListener("change", () => {
    readBundle();
    left.value = bundleLetter.value;
    const preferred = exampleFollowers[left.value] || "a";
    if ([...right.options].some((option) => option.value === preferred)) right.value = preferred;
    changePair();
  });
  resetPair.addEventListener("click", () => {
    delete kerning[pair()];
    readPair();
    schedule(0);
  });
  resetBundle.addEventListener("click", () => {
    bundleAmounts[bundleLetter.value] = defaults[bundleLetter.value];
    readBundle();
    schedule(0);
  });
  editor.addEventListener("submit", async (event) => {
    event.preventDefault();
    const settings = read();
    if (!settings || save.disabled) return;
    try {
      saved = await saveSettings(settings);
      close();
      open.focus({preventScroll: true});
    } catch (error) {
      notice(error.message, true);
    }
  });
  document.getElementById("cancel-font-settings").addEventListener("click", () => {
    close();
    open.focus({preventScroll: true});
  });
  document.getElementById("reset-font-settings").addEventListener("click", () => {
    const {T, ...kerning_bundles} = defaults;
    write({t_kerning: T, kerning_bundles});
    schedule(0);
  });

  return {
    close,
    getSaved() { return saved; },
    setSaved(settings) { saved = settings; },
    setAvailable(characters, extraction) {
      contextual.setReview(extraction);
      available = characters.length > 0;
      open.disabled = !available || fields.disabled;
      if (!available) close();
      const choices = characters.filter((character) => /^[!-~]$/.test(character));
      kerningTools.hidden = !choices.length;
      alignCaps.disabled = !choices.some((character) => /^[A-Z]$/.test(character));
      const availableBundles = Object.keys(defaults).filter((character) => choices.includes(character));
      const currentBundle = bundleLetter.value;
      bundlePanel.hidden = !availableBundles.length;
      bundleLetter.replaceChildren(...availableBundles.map((character) => new Option("After " + character, character)));
      if (availableBundles.includes(currentBundle)) bundleLetter.value = currentBundle;
      for (const [select, preferred] of [[left, "T"], [right, "o"]]) {
        const current = select.value;
        select.replaceChildren(...choices.map((value) => new Option(value, value)));
        if (choices.includes(current)) select.value = current;
        else if (choices.includes(preferred)) select.value = preferred;
      }
    },
    setLocked(locked) {
      fields.disabled = locked;
      open.disabled = !available || locked;
    },
  };
}
