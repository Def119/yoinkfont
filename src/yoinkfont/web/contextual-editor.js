export function createContextualEditor(onChange) {
  const after = document.getElementById("contextual-after");
  const letter = document.getElementById("contextual-letter");
  const crop = document.getElementById("contextual-crop");
  const panel = document.getElementById("contextual-tools");
  const list = document.getElementById("contextual-rules");
  const comparison = document.getElementById("contextual-comparison");
  const samples = ["contextual-off", "contextual-on"].map((id) => document.getElementById(id));
  const status = document.getElementById("contextual-status");
  const pair = () => after.value + letter.value;
  let available = {};
  let words = [];
  let rules = {};
  let applied = {};
  let fontFamily = "";

  function choices(select, letters, preferred) {
    const previous = select.value;
    select.replaceChildren(...letters.map((value) => new Option(
      value + (Object.hasOwn(available, value) ? "" : " (missing)"), value,
    )));
    if (letters.includes(previous)) select.value = previous;
    else if (letters.includes(preferred)) select.value = preferred;
  }

  function syncMenus() {
    const keys = Object.keys(available);
    choices(after, [...new Set([...keys, ...Object.keys(rules).map((key) => key[0])])], "T");
    const targets = keys.filter((key) => available[key].length);
    choices(letter, [...new Set([...targets, ...Object.keys(rules).map((key) => key[1])])], "o");
    render();
  }

  function render() {
    const selected = pair();
    const hasPair = after.value && letter.value;
    const alternates = available[letter.value] || [];
    const saved = rules[selected];
    crop.replaceChildren(new Option("Default form", ""));
    for (const [index, candidate] of alternates.entries()) {
      const word = words[candidate.word_id];
      const label = candidate.replacement ? "Manual replacement" : "“" + word.text + "” · crop " + (index + 1);
      const option = new Option(label + (candidate.review_reason ? " (flagged)" : ""), candidate.id);
      option.disabled = !Object.hasOwn(available, after.value);
      crop.add(option);
    }
    if (saved && !alternates.some((candidate) => candidate.id === saved)) {
      crop.add(new Option("Saved crop unavailable", saved));
    }
    crop.value = saved || "";
    crop.disabled = !hasPair || (!alternates.length && !saved) || (!Object.hasOwn(available, after.value) && !saved);
    list.replaceChildren(...Object.keys(rules).sort().map((key) => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = key;
      button.setAttribute("aria-pressed", String(key === selected));
      button.addEventListener("click", () => {
        [after.value, letter.value] = key;
        render();
        crop.focus();
      });
      return button;
    }));
    comparison.hidden = !fontFamily || !hasPair;
    for (const sample of samples) {
      sample.style.fontFamily = fontFamily;
      sample.textContent = selected;
    }
    if (!hasPair) status.textContent = "This run has no letter with another captured form.";
    else if (!fontFamily) status.textContent = "Updating preview…";
    else if (applied[selected]) status.textContent = "The alternate applies after “" + after.value + "”.";
    else if (saved) status.textContent = "This rule is inactive until its crop and neighbor are available.";
    else status.textContent = "The default form is used in this pair.";
  }

  after.addEventListener("change", render);
  letter.addEventListener("change", render);
  crop.addEventListener("change", () => {
    const key = pair();
    if (crop.value) rules[key] = crop.value;
    else delete rules[key];
    fontFamily = "";
    if (!crop.value) syncMenus();
    else render();
    onChange();
  });

  return {
    contains: (element) => panel.contains(element),
    rules: () => ({...rules}),
    setRules(value) {
      rules = {...value};
      applied = {};
      fontFamily = "";
      syncMenus();
    },
    preview(family, result) {
      fontFamily = family;
      applied = result;
      render();
    },
    setReview(extraction) {
      words = extraction?.words || [];
      available = Object.fromEntries((extraction?.glyphs || [])
        .filter((slot) => /^[a-z]$/i.test(slot.character) && slot.selected)
        .map((slot) => [slot.character, slot.candidates.filter((candidate) => candidate.id !== slot.selected)]));
      syncMenus();
    },
  };
}
