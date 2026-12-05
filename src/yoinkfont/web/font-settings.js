export function createFontSettingsEditor(getProject, saveSettings) {
  const open = document.getElementById("adjust-font");
  const editor = document.getElementById("font-settings-editor");
  const fields = document.getElementById("font-settings-fields");
  const inputs = [...fields.querySelectorAll("input")];
  const save = document.getElementById("save-font-settings");
  const draft = document.getElementById("font-draft");
  const status = document.getElementById("font-draft-status");
  let saved = {};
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
  }

  function read() {
    if (inputs.some((input) => !input.validity.valid)) return null;
    return Object.fromEntries(inputs.map((input) => [input.name, input.valueAsNumber]));
  }

  function abortPreview() {
    clearTimeout(timer);
    pending?.abort();
  }

  function close() {
    abortPreview();
    if (face) document.fonts.delete(face);
    face = undefined;
    editor.hidden = draft.hidden = true;
    open.setAttribute("aria-expanded", "false");
  }

  function schedule(delay = 120) {
    abortPreview();
    save.disabled = true;
    const settings = read();
    if (!settings) {
      notice("Enter a value within each field’s range.", true);
      return;
    }
    const {project, revision} = getProject();
    const controller = new AbortController();
    pending = controller;
    notice("Updating preview…");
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
        save.disabled = inputs.every((input) => input.valueAsNumber === (saved[input.name] ?? Number(input.defaultValue)));
      } catch (error) {
        if (!controller.signal.aborted) notice(error.message, true);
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
  editor.addEventListener("input", () => schedule());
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
    write({});
    schedule(0);
  });

  return {
    close,
    setSaved(settings) { saved = settings; },
    setAvailable(ready) {
      available = ready;
      open.disabled = !available || fields.disabled;
      if (!ready) close();
    },
    setLocked(locked) {
      fields.disabled = locked;
      open.disabled = !available || locked;
    },
  };
}
