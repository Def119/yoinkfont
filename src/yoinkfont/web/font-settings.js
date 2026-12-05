export function createFontSettingsEditor(getProject, saveSettings) {
  const open = document.getElementById("adjust-font");
  const editor = document.getElementById("font-settings-editor");
  const fields = document.getElementById("font-settings-fields");
  const inputs = [...fields.querySelectorAll("input[name]")];
  const save = document.getElementById("save-font-settings");
  const draft = document.getElementById("font-draft");
  const status = document.getElementById("font-draft-status");
  const kerningTools = document.getElementById("kerning-tools");
  const left = document.getElementById("kern-left");
  const right = document.getElementById("kern-right");
  const amount = document.getElementById("kern-amount");
  const resetPair = document.getElementById("reset-kern-pair");
  const pairList = document.getElementById("kern-pairs");
  const bundlePanel = document.getElementById("kern-bundle");
  const bundleAmount = document.getElementById("t-kerning");
  const bundleList = document.getElementById("kern-bundle-pairs");
  const resetBundle = document.getElementById("reset-kern-bundle");
  const comparison = document.getElementById("kern-comparison");
  const samples = ["kern-off", "kern-on"].map((id) => document.getElementById(id));
  const appliedText = document.getElementById("kern-applied");
  const signed = new Intl.NumberFormat(undefined, {signDisplay: "exceptZero"});
  const defaultBundle = -80;
  const pair = () => left.value + right.value;
  let saved = {};
  let kerning = {};
  let appliedKerning = {};
  let bundleKerning = {};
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
    kerning = {...settings.kerning};
    readPair();
  }

  function read() {
    if (inputs.some((input) => !input.validity.valid) || (!kerningTools.hidden && !amount.validity.valid)) return null;
    return {...Object.fromEntries(inputs.map((input) => [input.name, input.valueAsNumber])), kerning};
  }

  function readPair() {
    amount.value = kerning[pair()] ?? bundleKerning[pair()] ?? 0;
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
    resetBundle.disabled = bundleAmount.valueAsNumber === defaultBundle;
    const overrides = Object.entries(kerning).sort(([a], [b]) => a.localeCompare(b));
    pairList.replaceChildren(...overrides.map(([key, value]) => pairButton(key, value)));
    pairList.hidden = !pairList.childElementCount;
  }

  function changePair() {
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
    } else if (Object.hasOwn(bundleKerning, selected)) {
      const requested = bundleAmount.valueAsNumber;
      if (requested) {
        source = adjustment === requested ? " From the T bundle." : " T bundle limited by ink clearance.";
      }
    } else if (selected.startsWith("T") && bundleAmount.valueAsNumber) {
      source = " Outside the T bundle.";
    }
    appliedText.textContent = "Applied " + signed.format(adjustment) + " units." + source;
    bundleList.replaceChildren(...Object.entries(bundleKerning).map(([key, value]) => pairButton(key, value)));
    comparison.hidden = false;
  }

  function editPair() {
    if (!amount.validity.valid) return;
    if (amount.valueAsNumber || Object.hasOwn(bundleKerning, pair())) kerning[pair()] = amount.valueAsNumber;
    else delete kerning[pair()];
    updatePairList();
  }

  function sameAsSaved(settings) {
    const savedPairs = saved.kerning || {};
    return inputs.every(({name, defaultValue}) => settings[name] === (saved[name] ?? Number(defaultValue))) &&
      Object.keys(settings.kerning).length === Object.keys(savedPairs).length &&
      Object.entries(settings.kerning).every(([key, value]) => savedPairs[key] === value);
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
    save.disabled = true;
    resetBundle.disabled = bundleAmount.valueAsNumber === defaultBundle;
    const settings = read();
    if (!settings) {
      notice("Enter a value within each field’s range.", true);
      if (!amount.validity.valid) appliedText.textContent = "Enter a value from −200 to 200.";
      return;
    }
    const {project, revision} = getProject();
    const controller = new AbortController();
    pending = controller;
    notice("Updating preview…");
    if (!kerningTools.hidden) appliedText.textContent = "Updating spacing…";
    timer = setTimeout(async () => {
      try {
        const response = await fetch("/v1/projects/" + project + "/settings/preview", {
          method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({revision, settings}), signal: controller.signal,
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
        bundleKerning = JSON.parse(response.headers.get("X-Yoinkfont-Kerning-Bundle") || "{}");
        readPair();
        previewCurrent = true;
        showPairComparison();
        save.disabled = sameAsSaved(settings);
      } catch (error) {
        if (!controller.signal.aborted) {
          notice(error.message, true);
          appliedText.textContent = "Spacing preview unavailable.";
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
    if (event.target === left || event.target === right) return;
    if (event.target === amount) editPair();
    schedule();
  });
  left.addEventListener("change", changePair);
  right.addEventListener("change", changePair);
  resetPair.addEventListener("click", () => {
    delete kerning[pair()];
    readPair();
    schedule(0);
  });
  resetBundle.addEventListener("click", () => {
    bundleAmount.value = defaultBundle;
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
    write({t_kerning: defaultBundle});
    schedule(0);
  });

  return {
    close,
    setSaved(settings) { saved = settings; },
    setAvailable(characters) {
      available = characters.length > 0;
      open.disabled = !available || fields.disabled;
      if (!available) close();
      const choices = characters.filter((character) => /^[!-~]$/.test(character));
      kerningTools.hidden = !choices.length;
      bundlePanel.hidden = !choices.includes("T");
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
