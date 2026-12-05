export function createContextualEditor(onChange) {
  const after = document.getElementById("contextual-after");
  const letter = document.getElementById("contextual-letter");
  const crop = document.getElementById("contextual-crop");
  const trySuggestion = document.getElementById("try-contextual-suggestion");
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
  let suggestion = null;
  let checkedPair = null;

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
    const suggested = !saved && suggestion?.pair === selected
      ? alternates.find((candidate) => candidate.id === suggestion.candidate) : null;
    trySuggestion.hidden = !suggested;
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
        choosePair();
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
    else if (suggested) {
      const reason = suggestion.reason === "clearance" ? "gives the letters more clearance" : "reduces the gap";
      status.textContent = "The crop from “" + words[suggested.word_id].text + "” " + reason + " in “" + selected + "”.";
    }
    else if (checkedPair === selected) status.textContent = "No captured alternate showed a better fit for this pair.";
    else status.textContent = "The default form is used in this pair.";
  }

  function choosePair() {
    suggestion = null;
    checkedPair = null;
    render();
    onChange();
  }

  function applyCrop(value) {
    const key = pair();
    if (value) rules[key] = value;
    else delete rules[key];
    fontFamily = "";
    suggestion = null;
    checkedPair = null;
    if (!value) syncMenus();
    else render();
    onChange();
  }

  after.addEventListener("change", choosePair);
  letter.addEventListener("change", choosePair);
  crop.addEventListener("change", () => applyCrop(crop.value));
  trySuggestion.addEventListener("click", () => {
    if (suggestion?.pair === pair()) {
      applyCrop(suggestion.candidate);
      crop.focus();
    }
  });
  panel.addEventListener("toggle", () => {
    if (panel.open && checkedPair !== pair()) choosePair();
  });

  return {
    contains: (element) => panel.contains(element),
    rules: () => ({...rules}),
    pairToCheck() {
      const selected = pair();
      return panel.open && /^[A-Za-z]{2}$/.test(selected) && !rules[selected] ? selected : null;
    },
    clearSuggestion() {
      suggestion = null;
      checkedPair = null;
      render();
    },
    setRules(value) {
      rules = {...value};
      applied = {};
      fontFamily = "";
      suggestion = null;
      checkedPair = null;
      syncMenus();
    },
    preview(family, result, pairChecked, recommended) {
      fontFamily = family;
      applied = result;
      checkedPair = pairChecked;
      suggestion = recommended;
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
