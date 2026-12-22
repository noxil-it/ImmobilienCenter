// Verhalten der Oberfläche. Alpine wird danach geladen und findet die Komponenten über alpine:init.
// Die Content-Security-Policy lässt nur Skripte aus Dateien zu (kein Skript in der Seite, kein on…-Attribut, kein
// eval): Was eine Vorlage an Verhalten braucht, steht hier und hängt an data-Attributen oder an einer Komponente.

// Seiten mit <meta name="ic-fresh"> (Startseite, Nachrichten): stellt der Browser sie beim Zurückgehen aus seinem
// Speicher wieder her, neu laden, damit z. B. eben geöffnete Nachrichten nicht mehr als neu dastehen
window.addEventListener("pageshow", (event) => {
  if (event.persisted && document.querySelector('meta[name="ic-fresh"]')) location.reload();
});

// Seitenleiste einklappen: Der Knopf oben in der Leiste schaltet zwischen breit und nur Symbolen um; der
// Browser merkt sich die Wahl, das Skript im <head> setzt sie beim nächsten Laden vor dem ersten Zeichnen.
(() => {
  const root = document.documentElement;
  const desktop = window.matchMedia("(width >= 48rem)");
  const narrow = () => root.dataset.side === "schmal";
  let tip = null;
  const hideTip = () => {
    if (tip) tip.hidden = true;
  };
  const sync = () => {
    for (const button of document.querySelectorAll("[data-side-toggle]")) button.setAttribute("aria-expanded", String(!narrow()));
  };
  const set = (on) => {
    root.classList.add("side-moving"); // nur jetzt gleitet die Breite (input.css)
    if (on) root.dataset.side = "schmal";
    else delete root.dataset.side;
    try {
      localStorage.setItem("ic-side", on ? "schmal" : "breit");
    } catch (error) {
      /* privater Modus: Wahl gilt nur für diese Seite */
    }
    sync();
    hideTip();
    setTimeout(() => root.classList.remove("side-moving"), 220);
  };
  sync();
  document.addEventListener("click", (event) => {
    if (event.target.closest("[data-side-toggle]")) {
      set(!narrow());
      return;
    }
    // eingeklappt: Ein Punkt mit Unterpunkten (Verwaltung, Organisation) klappt die Leiste auf und zeigt sie
    const summary = event.target.closest(".side summary");
    if (summary && narrow() && desktop.matches && !event.target.closest("a")) {
      event.preventDefault();
      summary.parentElement.open = true;
      set(false);
    }
  });
  // eingeklappt steht der Name eines Punkts beim Überfahren und beim Erreichen mit der Tastatur daneben
  const showTip = (item) => {
    const label = item.querySelector(".side-label");
    if (!label || !narrow() || !desktop.matches) return hideTip();
    if (!tip) {
      tip = document.createElement("div");
      tip.className = "side-tip";
      tip.setAttribute("aria-hidden", "true");
      document.body.appendChild(tip);
    }
    const box = item.getBoundingClientRect();
    tip.textContent = label.textContent.trim();
    tip.style.left = `${box.right + 14}px`;
    tip.style.top = `${box.top + box.height / 2}px`;
    tip.hidden = false;
  };
  const over = (event) => {
    const item = event.target instanceof Element ? event.target.closest(".side-item") : null;
    if (item) showTip(item);
    else hideTip();
  };
  document.addEventListener("mouseover", over);
  document.addEventListener("focusin", over);
  document.addEventListener("scroll", hideTip, true);
})();

function csrfHeaders() {
  return {
    "Content-Type": "application/json",
    "X-CSRF-Token": document.querySelector('meta[name="csrf-token"]').content,
  };
}

// Texte, die dieses Skript selbst einsetzt (eine Stelle, falls die Oberfläche einmal übersetzt wird)
function icText(text) {
  return (window.icTexte && window.icTexte[text]) || text;
}

/** Öffnet ein Fenster (<dialog>) so, dass es von seinem Auslöser her aufgeht: Der Ursprung der Animation
 *  aus input.css liegt auf der Mitte des Knopfs, der es geöffnet hat. Ohne Auslöser geht es aus seiner Mitte auf. */
function icOpenDialog(dialog, trigger) {
  dialog.style.transformOrigin = "";
  dialog.showModal();
  if (!trigger || !trigger.isConnected) return;
  dialog.style.animation = "none"; // erst ohne laufende Animation messen
  const box = dialog.getBoundingClientRect();
  const from = trigger.getBoundingClientRect();
  dialog.style.transformOrigin =
    `${from.left + from.width / 2 - box.left}px ${from.top + from.height / 2 - box.top}px`;
  void dialog.offsetWidth; // damit die Animation danach von vorn beginnt
  dialog.style.animation = "";
}

// Seitenleiste: den gewählten Eintrag in den sichtbaren Teil holen (bei vielen Reitern rollt die Leiste)
document.addEventListener("DOMContentLoaded", () => {
  const current = document.querySelector('nav[data-hauptnavigation] [aria-current="page"]');
  if (current) current.scrollIntoView({ block: "nearest" });
});

// Vorschlagslisten (überall gleich): Ein Feld mit data-suggest="<id einer datalist>" zeigt die passenden Einträge
// in einer eigenen Liste statt in der des Browsers. Die Einträge stehen als <option value> in der datalist, eine
// zweite Zeile (z. B. E-Mail) in label; gesucht wird in beidem. Gewählt wird mit der Maus oder mit Pfeiltasten und
// Enter; ein freier Wert bleibt möglich. Eine Auswahl meldet sich am Feld mit input und change, wie eine Eingabe.
// Meint ein Eintrag mehr als seinen Text (eine Person, von der es zwei gleichen Namens geben kann), trägt die option
// data-id und das Feld data-suggest-id="<Name eines Felds im selben Formular>": Die Nummer des gewählten Eintrags
// geht dort mit; wer danach weitertippt, wählt neu.
// data-suggest-pick macht das Feld zur reinen Auswahl: Beim Hineingehen ist der Inhalt markiert und die
// ganze Liste offen, Lostippen ersetzt ihn und filtert, Enter nimmt den ersten Treffer. Wer das Feld verlässt, ohne
// gewählt zu haben, bekommt den vorigen Wert zurück; change meldet sich nur bei einer Auswahl.
(() => {
  const LIMIT = 50;
  const FIELD = "input[data-suggest]";
  const PICK = "input[data-suggest][data-suggest-pick]";
  let held = null; // Feld mit reiner Auswahl, das den Fokus hat: { input, value, id } vom letzten gültigen Stand
  let field = null; // das Feld, dessen Liste offen ist
  let items = [];
  let active = -1;
  let choosing = false;
  const box = document.createElement("ul");
  box.id = "ic-vorschlaege";
  box.className = "suggest";
  box.hidden = true;
  box.setAttribute("role", "listbox");
  box.setAttribute("aria-label", icText("Vorschläge"));

  function options(input) {
    const list = document.getElementById(input.dataset.suggest);
    if (!list) return [];
    return [...list.options].filter((o) => o.value)
      .map((o) => ({ value: o.value, label: o.getAttribute("label") || "", id: o.dataset.id || "" }));
  }

  function idField(input) {
    return input.dataset.suggestId && input.form ? input.form.elements[input.dataset.suggestId] : null;
  }

  function remember(input, id) {
    const target = idField(input);
    if (target) target.value = id;
  }

  function hide() {
    box.hidden = true;
    if (field) {
      field.setAttribute("aria-expanded", "false");
      field.removeAttribute("aria-activedescendant");
    }
    field = null;
  }

  function place() {
    if (!field) return;
    if (!field.isConnected) return hide();
    const host = field.closest("dialog") || document.body; // ein offener Dialog liegt über allem anderen
    if (box.parentNode !== host) host.append(box);
    const rect = field.getBoundingClientRect();
    const width = Math.min(Math.max(rect.width, items.some((item) => item.label) ? 384 : 256), window.innerWidth - 16);
    const below = window.innerHeight - rect.bottom - 12;
    const above = rect.top - 12;
    const up = below < 160 && above > below;
    box.style.width = width + "px";
    box.style.left = Math.max(8, Math.min(rect.left, window.innerWidth - 8 - width)) + "px";
    box.style.maxHeight = Math.max(96, Math.min(288, up ? above : below)) + "px";
    box.style.top = up ? "" : rect.bottom + 4 + "px";
    box.style.bottom = up ? window.innerHeight - rect.top + 4 + "px" : "";
    box.toggleAttribute("data-up", up);
  }

  function mark(index) {
    active = index;
    box.querySelectorAll('[role="option"]').forEach((row, i) => {
      row.classList.toggle("suggest-on", i === active);
      row.setAttribute("aria-selected", (i === active).toString());
      if (i === active) row.scrollIntoView({ block: "nearest" });
    });
    if (active >= 0) field.setAttribute("aria-activedescendant", "ic-vorschlag-" + active);
    else field.removeAttribute("aria-activedescendant");
  }

  // all: alle Einträge zeigen, auch wenn schon etwas im Feld steht (Pfeil nach unten)
  function show(input, all = false) {
    const words = all ? [] : input.value.toLowerCase().split(/\s+/).filter(Boolean);
    const found = options(input).filter((item) => {
      const text = (item.value + " " + item.label).toLowerCase();
      return words.every((word) => text.includes(word));
    });
    // nichts zu zeigen: kein Treffer, oder nur der Wert, der schon dasteht
    if (!found.length || (found.length === 1 && found[0].value === input.value)) return hide();
    if (field && field !== input) hide();
    field = input;
    items = found.slice(0, LIMIT);
    box.replaceChildren(...items.map((item, index) => {
      const row = document.createElement("li");
      row.id = "ic-vorschlag-" + index;
      row.className = "suggest-option";
      row.dataset.index = index;
      row.setAttribute("role", "option");
      const value = document.createElement("span");
      value.className = "suggest-value";
      value.textContent = item.value;
      row.append(value);
      if (item.label) {
        const label = document.createElement("span");
        label.className = "suggest-label";
        label.textContent = item.label;
        row.append(label);
      }
      return row;
    }));
    if (found.length > LIMIT) {
      const note = document.createElement("li");
      note.className = "suggest-note";
      note.textContent = icText("Weitere Treffer: bitte genauer eingeben.");
      box.append(note);
    }
    field.setAttribute("role", "combobox");
    field.setAttribute("aria-autocomplete", "list");
    field.setAttribute("aria-controls", box.id);
    field.setAttribute("aria-expanded", "true");
    box.hidden = false;
    place();
    mark(-1);
  }

  function choose(item) {
    const input = field;
    hide();
    choosing = true;
    input.value = item.value;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
    choosing = false;
    remember(input, item.id);
    if (held && held.input === input) held = { input, value: item.value, id: item.id };
  }

  document.addEventListener("focusin", (event) => {
    if (!event.target.matches(FIELD)) return;
    const input = event.target;
    input.setAttribute("autocomplete", "off"); // sonst legt der Browser frühere Eingaben darüber
    if (!input.matches(PICK)) return show(input);
    const target = idField(input);
    held = { input, value: input.value, id: target ? target.value : "" };
    // nach dem Klick, der den Fokus bringt: Er setzt sonst die Marke und hebt die Markierung auf
    setTimeout(() => { if (held && held.input === input && input.value === held.value) input.select(); }, 0);
    show(input, true);
  });
  document.addEventListener("input", (event) => {
    const input = event.target;
    if (choosing || !input.matches(FIELD)) return;
    remember(input, "");
    show(input);
    if (input.matches(PICK) && field === input && items.length) mark(0); // Enter nimmt den ersten Treffer
  });
  document.addEventListener("click", (event) => {
    const input = event.target;
    if (input === field || !input.matches(FIELD)) return;
    show(input, Boolean(held && held.input === input && input.value === held.value)); // Klick ins Feld, das schon den Fokus hat
  });
  document.addEventListener("focusout", (event) => {
    const input = event.target;
    if (input === field) hide();
    if (!held || held.input !== input) return;
    if (input.value !== held.value) { // getippt, aber nichts gewählt: zurück zum vorigen Stand
      input.value = held.value;
      remember(input, held.id);
    }
    held = null;
  });
  // reine Auswahl: Eine getippte, nicht gewählte Eingabe ist keine Änderung
  document.addEventListener("change", (event) => {
    if (!choosing && event.target instanceof Element && event.target.matches(PICK)) event.stopImmediatePropagation();
  }, true);
  // vor den Tasten des Felds selbst: Enter wählt den markierten Vorschlag, statt hinzuzufügen oder zu speichern
  document.addEventListener("keydown", (event) => {
    const input = event.target;
    if (!(input instanceof Element) || !input.matches(FIELD)) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (field !== input) show(input, true);
      if (field !== input) return;
      event.preventDefault();
      const step = event.key === "ArrowDown" ? 1 : -1;
      mark(active < 0 ? (step > 0 ? 0 : items.length - 1) : (active + step + items.length) % items.length);
    } else if (event.key === "Enter" && field === input && active >= 0) {
      event.preventDefault();
      event.stopPropagation();
      choose(items[active]);
    } else if (event.key === "Escape" && field === input) {
      event.preventDefault();
      event.stopPropagation();
      hide();
    }
  }, true);
  box.addEventListener("mousedown", (event) => {
    event.preventDefault(); // das Feld behält den Fokus
    const row = event.target.closest('[role="option"]');
    if (row) choose(items[Number(row.dataset.index)]);
  });
  box.addEventListener("mousemove", (event) => {
    const row = event.target.closest('[role="option"]');
    if (row && Number(row.dataset.index) !== active) mark(Number(row.dataset.index));
  });
  window.addEventListener("scroll", (event) => { if (event.target !== box) place(); }, true);
  window.addEventListener("resize", place);
})();

// Auswahlfelder (überall gleich): Ein <select> klappt nicht die Liste des Browsers auf, sondern eine eigene im Stil
// der Vorschlagslisten. Das <select> bleibt das Feld (Wert, Pflichtfeld, x-model, change); ersetzt wird nur die
// aufgeklappte Liste. Die Einträge werden bei jedem Öffnen aus dem Feld gelesen, auch Gruppen (<optgroup>) und
// solche, die Alpine erst später einsetzt. Geöffnet wird mit Klick, Leertaste oder Pfeiltaste; Pfeile, Pos1/Ende und
// Buchstaben bewegen die Marke, Enter oder Klick wählt, Esc schließt. Mit dem Finger bleibt die Auswahl des Geräts;
// data-native am Feld lässt es ganz beim Browser.
(() => {
  const FIELD = "select:not([multiple]):not([data-native])";
  let field = null; // das Feld, dessen Liste offen ist
  let items = []; // { option, row, off }
  let active = -1;
  let typed = "";
  let typedAt = 0;
  let finger = false;
  const box = document.createElement("ul");
  box.id = "ic-auswahl";
  box.className = "suggest select-list";
  box.hidden = true;
  box.setAttribute("role", "listbox");

  const usable = (el) => el instanceof HTMLSelectElement && el.matches(FIELD) && el.size <= 1 && !el.disabled;

  function close() {
    box.hidden = true;
    if (field) {
      field.removeAttribute("aria-expanded");
      field.removeAttribute("aria-controls");
      field.removeAttribute("aria-activedescendant");
    }
    field = null;
    items = [];
    active = -1;
    typed = "";
  }

  function place() {
    if (!field) return;
    const rect = field.getBoundingClientRect();
    if (!field.isConnected || (!rect.width && !rect.height)) return close(); // entfernt oder ausgeblendet
    const host = field.closest("dialog") || document.body; // ein offener Dialog liegt über allem anderen
    if (box.parentNode !== host) host.append(box);
    const room = window.innerWidth - 16;
    const below = window.innerHeight - rect.bottom - 12;
    const above = rect.top - 12;
    const up = below < 200 && above > below;
    box.style.minWidth = Math.min(rect.width, room) + "px";
    box.style.maxWidth = Math.min(Math.max(rect.width, 448), room) + "px";
    box.style.maxHeight = Math.max(96, Math.min(352, up ? above : below)) + "px";
    box.style.top = up ? "" : rect.bottom + 4 + "px";
    box.style.bottom = up ? window.innerHeight - rect.top + 4 + "px" : "";
    box.toggleAttribute("data-up", up);
    box.style.left = "0px"; // erst die eigene Breite finden, dann am Feld ausrichten
    box.style.left = Math.max(8, Math.min(rect.left, window.innerWidth - 8 - box.offsetWidth)) + "px";
  }

  function mark(index) {
    active = index;
    items.forEach((item, i) => item.row.classList.toggle("suggest-on", i === active));
    if (active < 0) return field.removeAttribute("aria-activedescendant");
    items[active].row.scrollIntoView({ block: "nearest" });
    field.setAttribute("aria-activedescendant", items[active].row.id);
  }

  // nächster wählbarer Eintrag ab from in Richtung step (ohne Umlauf)
  function next(from, step) {
    for (let i = from; i >= 0 && i < items.length; i += step) if (!items[i].off) return i;
    return -1;
  }

  function open(select) {
    if (field) close();
    field = select;
    const rows = [];
    const add = (option) => {
      if (option.hidden) return;
      const off = option.disabled || (option.parentElement instanceof HTMLOptGroupElement && option.parentElement.disabled);
      const row = document.createElement("li");
      row.id = "ic-auswahl-" + items.length;
      row.className = "suggest-option";
      row.dataset.index = items.length;
      row.setAttribute("role", "option");
      row.setAttribute("aria-selected", option.selected.toString());
      if (off) row.setAttribute("aria-disabled", "true");
      const text = document.createElement("span");
      text.className = "suggest-value";
      text.textContent = option.label || " ";
      row.append(text);
      items.push({ option, row, off });
      rows.push(row);
    };
    for (const child of select.children) {
      if (child instanceof HTMLOptionElement && !child.hidden) add(child);  // versteckt: nur Beschriftung des Felds
      if (!(child instanceof HTMLOptGroupElement)) continue;
      const head = document.createElement("li");
      head.className = "suggest-group";
      head.setAttribute("role", "presentation");
      head.textContent = child.label;
      rows.push(head);
      for (const option of child.children) if (option instanceof HTMLOptionElement) add(option);
    }
    box.replaceChildren(...rows);
    field.setAttribute("aria-controls", box.id);
    field.setAttribute("aria-expanded", "true");
    box.hidden = false;
    place();
    if (!field) return;
    const chosen = items.findIndex((item) => item.option.selected && !item.off);
    mark(chosen >= 0 ? chosen : next(0, 1));
  }

  function choose(item) {
    const select = field;
    if (!item || item.off) return;
    close();
    if (item.option.selected) return;
    item.option.selected = true;
    select.dispatchEvent(new Event("input", { bubbles: true }));
    select.dispatchEvent(new Event("change", { bubbles: true }));
  }

  // Buchstaben springen zum Eintrag, der so beginnt (derselbe Buchstabe mehrmals: der nächste davon); ab zwei
  // Zeichen zählt auch eine Stelle mitten im Text
  function seek(char) {
    const now = Date.now();
    typed = now - typedAt > 800 ? char : typed + char;
    typedAt = now;
    const same = [...typed].every((c) => c === typed[0]);
    const word = same ? typed[0] : typed;
    const start = same ? active + 1 : Math.max(active, 0);
    const order = items.map((_, i) => (start + i) % items.length).filter((i) => !items[i].off);
    const text = (i) => items[i].option.label.toLowerCase();
    let hit = order.find((i) => text(i).startsWith(word));
    if (hit === undefined && word.length > 1) hit = order.find((i) => text(i).includes(word));
    if (hit !== undefined) mark(hit);
  }

  document.addEventListener("pointerdown", (event) => { finger = event.pointerType !== "mouse"; }, true);
  document.addEventListener("mousedown", (event) => {
    const target = event.target instanceof Element ? event.target : null;
    if (target && box.contains(target)) return;
    const select = target && target.closest("select");
    if (!usable(select) || finger || event.button !== 0) {
      if (field && select !== field) close();
      return;
    }
    event.preventDefault(); // der Browser klappt seine Liste nicht auf
    select.focus();
    if (field === select) close();
    else open(select);
  }, true);
  document.addEventListener("focusout", (event) => {
    if (event.target === field) close();
  });
  document.addEventListener("keydown", (event) => {
    const select = event.target;
    if (!usable(select) || event.ctrlKey || event.metaKey) return;
    const key = event.key;
    if (field !== select) {
      if (key === " " || key === "ArrowDown" || key === "ArrowUp" || key === "F4") {
        event.preventDefault();
        open(select);
      }
      return;
    }
    if (key === "Tab") return close();
    event.preventDefault();
    event.stopPropagation(); // Esc schließt nur die Liste, nicht den Dialog darum
    if (key === "ArrowDown" || key === "ArrowUp") {
      const step = key === "ArrowDown" ? 1 : -1;
      const hit = next(active + step, step);
      if (hit >= 0) mark(hit);
    } else if (key === "Home" || key === "PageUp") mark(next(0, 1));
    else if (key === "End" || key === "PageDown") mark(next(items.length - 1, -1));
    else if (key === "Enter" || (key === " " && Date.now() - typedAt > 800)) {
      if (active >= 0) choose(items[active]);
      else close();
    } else if (key === "Escape" || key === "F4") close();
    else if (key.length === 1 && !event.altKey) seek(key.toLowerCase());
  }, true);
  box.addEventListener("mousedown", (event) => {
    event.preventDefault(); // das Feld behält den Fokus
    const row = event.target.closest('[role="option"]');
    if (row) choose(items[Number(row.dataset.index)]);
  });
  box.addEventListener("mousemove", (event) => {
    const row = event.target.closest('[role="option"]');
    if (row && Number(row.dataset.index) !== active && !items[Number(row.dataset.index)].off) mark(Number(row.dataset.index));
  });
  window.addEventListener("scroll", (event) => { if (event.target !== box) place(); }, true);
  window.addEventListener("resize", place);
})();

// Rückfragen (überall gleich,: Ein Absende-Knopf oder ein Formular mit data-frage="…" fragt vor dem Absenden
// in einem eigenen Fenster nach, nicht im Dialog des Browsers. Überschrift ist der Fragesatz, der Rest steht darunter;
// der Knopf zum Bestätigen trägt die Beschriftung des auslösenden Knopfs. data-halten: Der Knopf muss gedrückt
// gehalten werden (Unumkehrbares, bei dem mehr verschwindet als der Eintrag selbst). data-fragefeld="<Feld>" nimmt
// zum Wert dieses Felds die Frage aus data-frage-<wert>, sonst data-frage. Aus einem Skript: icConfirm(text, {…});
// origin nennt dort das Element, von dem her das Fenster aufgeht.
(() => {
  const HOLD_MS = 1200;
  const DANGER = /\/(loeschen|entfernen|zuruecksetzen)\/?(\?|$)/;
  let dialog = null;
  let settle = null;

  // Zerlegt in Sätze. Getrennt wird nach einem Fragezeichen und nach Punkt oder Ausrufezeichen hinter einem Wort ab
  // fünf Zeichen: Abkürzungen (Dr., z. B., bzw.) und Zahlen mit Punkt bleiben im Satz.
  function sentences(text) {
    const parts = [];
    const cut = /((?:[^\s.!?]{5,}[.!])|\?)\s+/g;
    let start = 0;
    let hit;
    while ((hit = cut.exec(text))) {
      parts.push(text.slice(start, hit.index + hit[1].length));
      start = cut.lastIndex;
    }
    parts.push(text.slice(start));
    return parts.map((part) => part.trim()).filter(Boolean);
  }

  function build() {
    dialog = document.createElement("dialog");
    dialog.className = "confirm-dialog";
    dialog.setAttribute("aria-labelledby", "ic-frage-titel");
    dialog.innerHTML =
      '<h2 id="ic-frage-titel" class="confirm-title"></h2><p id="ic-frage-text" class="confirm-text"></p>' +
      '<p class="confirm-hint" data-hint></p><div class="confirm-actions">' +
      '<button type="button" class="btn btn-quiet" data-no></button>' +
      '<button type="button" class="btn" data-yes><span class="hold-fill" aria-hidden="true"></span><span data-label></span></button></div>';
    dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.close(); });
    dialog.addEventListener("close", () => {
      const done = settle;
      settle = null;
      if (done) done(dialog.returnValue === "ja");
    });
    dialog.querySelector("[data-no]").addEventListener("click", () => dialog.close());
    document.body.append(dialog);
  }

  /** Fragt nach; liefert ein Versprechen mit true (bestätigt) oder false. */
  function ask(text, { label = "", danger = false, hold = false, origin = null } = {}) {
    if (!dialog) build();
    if (dialog.open) dialog.close();
    const parts = sentences(text);
    const at = parts.findIndex((part) => part.endsWith("?"));
    const title = at >= 0 ? parts.splice(at, 1)[0] : parts.shift() || "";
    const rest = dialog.querySelector("#ic-frage-text");
    dialog.querySelector("#ic-frage-titel").textContent = title;
    rest.textContent = parts.join(" ");
    rest.hidden = !parts.length;
    dialog.querySelector("[data-no]").textContent = icText("Abbrechen");
    // der Knopf entsteht je Frage neu: so hängt nichts von der vorigen an ihm
    const old = dialog.querySelector("[data-yes]");
    const yes = old.cloneNode(true);
    old.replaceWith(yes);
    yes.className = "btn " + (danger || hold ? "btn-danger" : "btn-primary") + (hold ? " hold" : "");
    yes.querySelector("[data-label]").textContent = label || icText("Bestätigen");
    const hint = dialog.querySelector("[data-hint]");
    hint.textContent = hold ? icText("Zum Bestätigen gedrückt halten.") : "";
    hint.hidden = !hold;
    const agree = () => dialog.close("ja");
    if (!hold) yes.addEventListener("click", agree);
    else {
      let timer = null;
      let byKey = false;
      let asked = false;
      const start = () => {
        if (timer) return;
        yes.classList.add("hold-on");
        timer = setTimeout(agree, HOLD_MS);
      };
      const stop = () => {
        clearTimeout(timer);
        timer = null;
        yes.classList.remove("hold-on");
      };
      yes.style.setProperty("--hold", HOLD_MS + "ms");
      yes.addEventListener("pointerdown", (event) => { if (event.button === 0) start(); });
      for (const name of ["pointerup", "pointerleave", "pointercancel", "blur"]) yes.addEventListener(name, stop);
      yes.addEventListener("contextmenu", (event) => event.preventDefault()); // langes Tippen öffnet sonst ein Menü
      yes.addEventListener("keydown", (event) => {
        if (event.key !== " " && event.key !== "Enter") return;
        event.preventDefault();
        byKey = true;
        if (!event.repeat) start();
      });
      yes.addEventListener("keyup", (event) => {
        if (event.key !== " " && event.key !== "Enter") return;
        event.preventDefault();
        stop();
        setTimeout(() => { byKey = false; });
      });
      // Ein Klick ohne Zeiger und ohne Taste kommt von einer Bedienhilfe: Sie kann nicht halten, zweimal auslösen genügt.
      yes.addEventListener("click", (event) => {
        if (event.detail !== 0 || byKey) return;
        if (asked) return agree();
        asked = true;
        hint.textContent = icText("Zum Bestätigen noch einmal auslösen.");
      });
    }
    dialog.returnValue = "";
    icOpenDialog(dialog, origin);
    return new Promise((resolve) => { settle = resolve; });
  }
  window.icConfirm = ask;

  function question(form, submitter) {
    const source = [submitter, form].find((el) => el && el.dataset.frage !== undefined);
    if (!source) return null;
    let text = source.dataset.frage;
    const by = source.dataset.fragefeld && form.elements[source.dataset.fragefeld];
    if (by && by.value) text = source.getAttribute("data-frage-" + by.value) || text;
    if (!text) return null;
    let label = submitter ? submitter.textContent.trim() : "";
    if (label.length < 3 && submitter) label = submitter.getAttribute("aria-label") || submitter.title || "";
    if (label.length > 32) label = "";
    const target = (submitter && submitter.getAttribute("formaction")) || form.getAttribute("action") || "";
    return {
      text,
      label,
      origin: submitter,
      hold: source.hasAttribute("data-halten"),
      danger: DANGER.test(target) || Boolean(submitter && (submitter.classList.contains("btn-danger") || submitter.classList.contains("btn-remove"))),
    };
  }

  // Vor allen anderen (Einfangphase): Erst nach dem Ja läuft das Absenden mit allem weiter, was am Formular hängt.
  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || form.icBestaetigt) return;
    const found = question(form, event.submitter);
    if (!found) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    const submitter = event.submitter;
    ask(found.text, found).then((yes) => {
      if (!yes || !form.isConnected) return;
      form.icBestaetigt = true;
      try {
        if (submitter && submitter.isConnected && !submitter.disabled) form.requestSubmit(submitter);
        else form.requestSubmit();
      } finally {
        form.icBestaetigt = false;
      }
    });
  }, true);
})();

// Knöpfe mit Laufanzeige (überall gleich,: Ist ein Formular mit method="post" abgesendet, zeigt sein Knopf
// einen Laufbalken (.btn-busy), bis die nächste Seite da ist, und ein zweiter Klick sendet nicht noch einmal. Der
// Balken erscheint erst nach einem Augenblick: Was sofort antwortet, flackert nicht. Der Knopf wird dabei nicht
// gesperrt (disabled): Sein Name und seine Adresse (formaction) gingen sonst nicht mit. Ein Formular, dessen Antwort
// die Seite nicht verlässt (Datei zum Herunterladen), bekommt data-ohne-lauf.
(() => {
  const SHOW_MS = 350;
  const FREE_MS = 120000; // danach gilt der Versuch als verloren, das Formular lässt sich wieder absenden
  const running = new Map();

  function free(form) {
    const state = running.get(form);
    if (!state) return;
    clearTimeout(state.show);
    clearTimeout(state.end);
    if (state.button) {
      state.button.classList.remove("btn-busy");
      state.button.removeAttribute("aria-busy");
    }
    running.delete(form);
  }

  // nach allem, was am Formular hängt: Hat dort jemand das Absenden angehalten, läuft nichts
  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || event.defaultPrevented) return;
    const button = event.submitter || form.querySelector('button[type="submit"]');
    const own = (name) => (event.submitter && event.submitter.getAttribute("form" + name)) || form.getAttribute(name) || "";
    if (own("method").toLowerCase() !== "post" || !["", "_self"].includes(own("target"))) return;
    if (form.hasAttribute("data-ohne-lauf")) return;
    if (running.has(form)) return event.preventDefault();
    const state = { button, end: setTimeout(() => free(form), FREE_MS) };
    if (button) {
      button.setAttribute("aria-busy", "true");
      state.show = setTimeout(() => button.classList.add("btn-busy"), SHOW_MS);
    }
    running.set(form, state);
  });
  // „Zurück“ holt die Seite aus dem Speicher des Browsers: Dort liefe der Knopf sonst weiter
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) [...running.keys()].forEach(free);
  });
})();

// Datumsfelder. Aus <input type="date"> wird ein Textfeld in der Schreibweise der Anwendung (TT.MM.JJJJ) mit
// eigenem Kalender statt dem des Browsers; den Wert für den Server (JJJJ-MM-TT) trägt ein verstecktes Feld mit dem
// Namen. type="datetime-local" bekommt daneben ein Feld für die Uhrzeit, type="time" wird ein Textfeld (HH:MM).
// Ohne Skript bleiben die Felder des Browsers. Später eingefügte Felder werden von selbst umgestellt.
(() => {
  const lang = document.documentElement.lang || "de";
  const pad = (n) => String(n).padStart(2, "0");
  const toIso = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const show = (d) => `${pad(d.getDate())}.${pad(d.getMonth() + 1)}.${d.getFullYear()}`;
  const make = (y, m, d) => {
    const date = new Date(y, m - 1, d);
    return y > 999 && date.getFullYear() === y && date.getMonth() === m - 1 && date.getDate() === d ? date : null;
  };
  const fromIso = (text) => {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(text || "");
    return m ? make(Number(m[1]), Number(m[2]), Number(m[3])) : null;
  };
  const today = () => {
    const now = new Date();
    return new Date(now.getFullYear(), now.getMonth(), now.getDate());
  };
  // 17.12.2026, 17.12.26, 17.12. (dieses Jahr), 17/12/2026, 2026-12-17; ohne Trennzeichen 17122026 und 171226 (die
  // Zifferntastatur des iPhones hat keinen Punkt)
  function parseDate(text) {
    const t = text.trim();
    if (/^\d{4}-\d{1,2}-\d{1,2}$/.test(t)) {
      const [y, m, d] = t.split("-").map(Number);
      return make(y, m, d);
    }
    const plain = /^(\d{2})(\d{2})(\d{2}|\d{4})$/.exec(t);
    if (plain) return make(plain[3].length === 2 ? 2000 + Number(plain[3]) : Number(plain[3]), Number(plain[2]), Number(plain[1]));
    const m = /^(\d{1,2})[./\-\s](\d{1,2})(?:[./\-\s](\d{2}|\d{4}))?\.?$/.exec(t);
    if (!m) return null;
    const year = m[3] ? (m[3].length === 2 ? 2000 + Number(m[3]) : Number(m[3])) : new Date().getFullYear();
    return make(year, Number(m[2]), Number(m[1]));
  }
  // Felder einer Zeitspanne (data-rand="anfang" oder "ende") nehmen auch ein Jahr (2025) oder einen Monat (03.2025):
  // gemeint ist dessen erster oder letzter Tag
  function read(input) {
    const edge = input.dataset.rand;
    // 032025 ist dort der März 2025, solange die letzten vier Ziffern ein Jahr sein können (sonst ein Tag: 010325)
    const m = edge ? /^(?:(\d{1,2})[./\-\s])?(\d{4})$/.exec(input.value.trim()) || /^(\d{2})((?:19|20|21)\d{2})$/.exec(input.value.trim()) : null;
    if (!m) return parseDate(input.value);
    const month = m[1] ? Number(m[1]) : edge === "ende" ? 12 : 1;
    if (month < 1 || month > 12) return null;
    return make(Number(m[2]), month, edge === "ende" ? new Date(Number(m[2]), month, 0).getDate() : 1);
  }
  // 7, 07, 7:30, 07.30, 730, 1930
  function parseTime(text) {
    const m = /^(\d{1,2})(?:[:.\s]?(\d{2}))?$/.exec(text.trim());
    if (!m || Number(m[1]) > 23 || Number(m[2] || 0) > 59) return null;
    return `${pad(Number(m[1]))}:${m[2] || "00"}`;
  }

  // Beim Tippen setzt das Feld die Punkte selbst: 24122026 wird 24.12.2026, und nach zwei Ziffern für Tag oder Monat
  // steht der Punkt schon da. Nur am Ende der Eingabe und nicht beim Löschen; wer selbst Punkte oder eine andere
  // Schreibweise tippt (1.2.26, 17/12, 2026-12-17), wird nicht umgeschrieben. Felder einer Zeitspanne nehmen auch
  // ein Jahr oder einen Monat und bleiben darum, wie getippt.
  function mask(input, event) {
    if (input.dataset.rand || event.isComposing || (event.inputType || "").startsWith("delete")) return;
    const text = input.value;
    if (!/^[\d.]+$/.test(text) || input.selectionStart !== text.length) return;
    if (text.endsWith("..")) {
      // der Punkt steht schon da: wer ihn aus Gewohnheit trotzdem tippt, bekommt keinen zweiten
      input.value = text.slice(0, -1);
      return;
    }
    const parts = text.split(".");
    if (parts.length > 3) return;
    let next = text;
    if (parts.slice(0, -1).every((part) => part.length === 2)) {
      // bis hierher einheitlich: die Ziffern neu auf Tag, Monat, Jahr verteilen (auch eingefügte acht am Stück)
      const digits = parts.join("").slice(0, 8);
      next = digits.slice(0, 2);
      if (digits.length >= 2) next += "." + digits.slice(2, 4);
      if (digits.length >= 4) next += "." + digits.slice(4);
    } else if (parts.length < 3 && parts[parts.length - 1].length === 2) next = text + ".";
    if (next !== text) input.value = next;
  }
  // Monat als MM.JJJJ (data-maske="monat"): der Punkt nach dem Monat kommt von selbst, 122026 wird 12.2026
  document.addEventListener("input", (event) => {
    const input = event.target;
    if (!(input instanceof HTMLInputElement) || input.dataset.maske !== "monat") return;
    if (event.isComposing || (event.inputType || "").startsWith("delete") || input.selectionStart !== input.value.length) return;
    if (/^\d{2}\.\.$/.test(input.value)) input.value = input.value.slice(0, -1);
    else if (/^\d{2,6}$/.test(input.value)) input.value = input.value.slice(0, 2) + "." + input.value.slice(2);
  });

  const state = new WeakMap(); // Textfeld -> { hidden, time }
  const limits = (input) => ({ min: fromIso(input.dataset.min), max: fromIso(input.dataset.max) });

  // Prüft die Eingabe und setzt den Wert für den Server. tidy: die Eingabe in die einheitliche Schreibweise bringen
  function check(input, tidy) {
    const { hidden, time } = state.get(input);
    const text = input.value.trim();
    let message = "";
    let iso = "";
    if (text) {
      const date = read(input);
      const { min, max } = limits(input);
      if (!date) message = icText("Bitte ein Datum eingeben, z. B. 17.12.2026.");
      else if (min && date < min) message = `${icText("Frühestens")} ${show(min)}.`;
      else if (max && date > max) message = `${icText("Spätestens")} ${show(max)}.`;
      else {
        iso = toIso(date);
        if (tidy) input.value = show(date);
      }
    } else if (tidy) input.value = "";
    input.setCustomValidity(message);
    if (!time) {
      hidden.value = iso;
      return;
    }
    const clock = time.value.trim() ? parseTime(time.value) : "";
    time.required = Boolean(text) || input.required;
    time.setCustomValidity(clock === null ? icText("Bitte eine Uhrzeit eingeben, z. B. 07:30.") : "");
    if (clock && tidy) time.value = clock;
    hidden.value = iso && clock ? `${iso}T${clock}` : "";
  }

  // ---- Kalender: einer für alle Felder
  const cal = document.createElement("div");
  cal.id = "ic-kalender";
  cal.className = "calendar";
  cal.hidden = true;
  cal.setAttribute("role", "dialog");
  cal.setAttribute("aria-label", icText("Datum wählen"));
  const monthName = new Intl.DateTimeFormat(lang, { month: "long", year: "numeric" });
  const weekName = new Intl.DateTimeFormat(lang, { weekday: "short" });
  const fullName = new Intl.DateTimeFormat(lang, { dateStyle: "full" });
  let field = null; // das Feld, zu dem der Kalender offen ist
  let cursor = null; // der Tag, auf dem die Tastatur steht
  let view = null; // erster Tag des gezeigten Monats

  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    if (tag === "button") node.type = "button";
    return node;
  };
  const allowed = (date) => {
    const { min, max } = limits(field);
    return !(min && date < min) && !(max && date > max);
  };

  function render(focus) {
    const chosen = read(field);
    const now = today();
    const first = new Date(view.getFullYear(), view.getMonth(), 1);
    const offset = (first.getDay() + 6) % 7; // die Woche beginnt am Montag
    const head = el("div", "cal-head");
    const back = el("button", "cal-nav", "‹");
    back.setAttribute("aria-label", icText("Vorheriger Monat"));
    back.dataset.step = "-1";
    const next = el("button", "cal-nav", "›");
    next.setAttribute("aria-label", icText("Nächster Monat"));
    next.dataset.step = "1";
    const title = el("p", "cal-title", monthName.format(first));
    title.setAttribute("aria-live", "polite");
    head.append(back, title, next);
    const grid = el("div", "cal-grid");
    for (let i = 0; i < 7; i += 1) {
      const name = el("span", "cal-week", weekName.format(new Date(2024, 0, 1 + i)).replace(".", "")); // 01.01.2024: Montag
      name.setAttribute("aria-hidden", "true");
      grid.append(name);
    }
    for (let i = 0; i < 42; i += 1) {
      const date = new Date(first.getFullYear(), first.getMonth(), 1 - offset + i);
      const day = el("button", "cal-day", String(date.getDate()));
      day.dataset.iso = toIso(date);
      day.setAttribute("aria-label", fullName.format(date));
      if (date.getMonth() !== first.getMonth()) day.classList.add("cal-out");
      if (date.getTime() === now.getTime()) day.classList.add("cal-today");
      if (chosen && date.getTime() === chosen.getTime()) {
        day.classList.add("cal-on");
        day.setAttribute("aria-pressed", "true");
      }
      day.disabled = !allowed(date);
      day.tabIndex = date.getTime() === cursor.getTime() ? 0 : -1;
      grid.append(day);
    }
    const foot = el("div", "cal-foot");
    const jump = el("button", "cal-link", icText("Heute"));
    jump.dataset.iso = toIso(now);
    jump.disabled = !allowed(now);
    foot.append(jump);
    if (!field.required) {
      const clear = el("button", "cal-link", icText("Leeren"));
      clear.dataset.clear = "1";
      foot.append(clear);
    }
    cal.replaceChildren(head, grid, foot);
    if (focus) cal.querySelector('.cal-day[tabindex="0"]')?.focus();
  }

  function place() {
    if (!field) return;
    if (!field.isConnected) return close();
    const rect = field.getBoundingClientRect();
    const width = cal.offsetWidth;
    const height = cal.offsetHeight;
    const below = window.innerHeight - rect.bottom - 12;
    const above = rect.top - 12;
    const up = below < height && above > below;
    cal.style.left = Math.max(8, Math.min(rect.left, window.innerWidth - 8 - width)) + "px";
    cal.style.top = up ? "" : rect.bottom + 4 + "px";
    cal.style.bottom = up ? window.innerHeight - rect.top + 4 + "px" : "";
    cal.toggleAttribute("data-up", up);
  }

  function open(input, focus) {
    if (input.disabled || input.readOnly) return;
    if (field === input && !focus) return;
    field = input;
    cursor = read(input) || today();
    view = new Date(cursor.getFullYear(), cursor.getMonth(), 1);
    const host = input.closest("dialog") || document.body; // ein offener Dialog liegt über allem anderen
    if (cal.parentNode !== host) host.append(cal);
    render(false);
    cal.hidden = false;
    input.setAttribute("aria-expanded", "true");
    place();
    if (focus) cal.querySelector('.cal-day[tabindex="0"]')?.focus();
  }

  function close(back) {
    if (!field) return;
    const input = field;
    field = null;
    cal.hidden = true;
    input.setAttribute("aria-expanded", "false");
    if (back) input.focus();
  }

  function pick(text) {
    const input = field;
    input.value = text;
    check(input, true);
    close(true);
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }

  // den Zeiger der Tastatur setzen; liegt der Tag in einem anderen Monat, wechselt die Ansicht mit
  function move(date) {
    cursor = date;
    view = new Date(date.getFullYear(), date.getMonth(), 1);
    render(true);
  }

  cal.addEventListener("click", (event) => {
    const target = event.target.closest("button");
    if (!target || !field) return;
    if (target.dataset.step) {
      view = new Date(view.getFullYear(), view.getMonth() + Number(target.dataset.step), 1);
      cursor = new Date(view);
      render(false);
      cal.querySelector(`.cal-nav[data-step="${target.dataset.step}"]`).focus();
    } else if (target.dataset.clear) pick("");
    else if (target.dataset.iso) pick(show(fromIso(target.dataset.iso)));
  });
  cal.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      return close(true);
    }
    if (!event.target.classList.contains("cal-day")) return;
    const days = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[event.key];
    const weekday = (cursor.getDay() + 6) % 7;
    let to = null;
    if (days) to = new Date(cursor.getFullYear(), cursor.getMonth(), cursor.getDate() + days);
    else if (event.key === "Home") to = new Date(cursor.getFullYear(), cursor.getMonth(), cursor.getDate() - weekday);
    else if (event.key === "End") to = new Date(cursor.getFullYear(), cursor.getMonth(), cursor.getDate() + 6 - weekday);
    else if (event.key === "PageUp" || event.key === "PageDown") {
      const month = cursor.getMonth() + (event.key === "PageUp" ? -1 : 1);
      const last = new Date(cursor.getFullYear(), month + 1, 0).getDate(); // der 31. bleibt im Zielmonat (30., 28.)
      to = new Date(cursor.getFullYear(), month, Math.min(cursor.getDate(), last));
    }
    if (!to) return;
    event.preventDefault();
    move(to);
  });
  document.addEventListener("pointerdown", (event) => {
    if (field && !cal.contains(event.target) && event.target !== field) close();
  }, true);
  document.addEventListener("focusin", (event) => {
    if (field && !cal.contains(event.target) && event.target !== field) close();
  });
  window.addEventListener("resize", place);
  window.addEventListener("scroll", (event) => { if (event.target !== cal) place(); }, true);

  // ---- Felder umstellen
  function enhance(input) {
    const withTime = input.type === "datetime-local";
    const start = input.getAttribute("value") || input.value || "";
    const hidden = document.createElement("input");
    hidden.type = "hidden";
    hidden.name = input.name;
    for (const edge of ["min", "max"]) {
      if (input.getAttribute(edge)) input.dataset[edge] = input.getAttribute(edge);
      input.removeAttribute(edge);
    }
    input.removeAttribute("name");
    input.type = "text";
    input.classList.add("date-input");
    input.placeholder ||= icText("TT.MM.JJJJ");
    input.maxLength = 10;
    input.size = 12;
    input.autocomplete = "off";
    input.setAttribute("inputmode", "numeric");
    input.setAttribute("aria-haspopup", "dialog");
    input.setAttribute("aria-expanded", "false");
    const date = fromIso(start);
    input.value = date ? show(date) : "";
    let time = null;
    if (withTime) {
      time = el("input", "input time-input");
      time.placeholder = icText("HH:MM");
      time.maxLength = 5;
      time.autocomplete = "off";
      time.setAttribute("inputmode", "numeric");
      time.setAttribute("aria-label", icText("Uhrzeit"));
      time.value = (/T(\d{2}:\d{2})/.exec(start) || [])[1] || "";
      const row = el("div", "date-row");
      input.before(row);
      row.append(input, time);
      row.after(hidden);
      time.addEventListener("input", () => check(input, false));
      time.addEventListener("change", () => check(input, true));
    } else input.after(hidden);
    state.set(input, { hidden, time });
    check(input, false);
    input.addEventListener("input", (event) => {
      mask(input, event);
      check(input, false);
      const typed = read(input);
      if (field === input && typed) {
        cursor = typed;
        view = new Date(typed.getFullYear(), typed.getMonth(), 1);
        render(false);
      }
    });
    input.addEventListener("change", () => check(input, true));
    input.addEventListener("click", () => open(input, false));
    input.addEventListener("keydown", (event) => {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        open(input, true);
      } else if (event.key === "Escape" && field === input) {
        event.preventDefault();
        event.stopPropagation();
        close();
      }
    });
  }

  function enhanceTime(input) {
    input.type = "text";
    input.classList.add("time-input");
    input.placeholder = icText("HH:MM");
    input.maxLength = 5;
    input.autocomplete = "off";
    input.setAttribute("inputmode", "numeric");
    const tidy = (write) => {
      const clock = input.value.trim() ? parseTime(input.value) : "";
      input.setCustomValidity(clock === null ? icText("Bitte eine Uhrzeit eingeben, z. B. 07:30.") : "");
      if (clock && write) input.value = clock;
    };
    input.addEventListener("input", () => tidy(false));
    input.addEventListener("change", () => tidy(true));
  }

  function scan(root) {
    const found = root.matches?.("input") ? [root] : [...root.querySelectorAll('input[type="date"], input[type="datetime-local"], input[type="time"]')];
    for (const input of found) {
      if (input.type === "time") enhanceTime(input);
      else if (input.type === "date" || input.type === "datetime-local") enhance(input);
    }
  }
  window.icDatumsfelder = scan;
  document.addEventListener("DOMContentLoaded", () => {
    scan(document);
    new MutationObserver((list) => {
      for (const change of list) for (const node of change.addedNodes) if (node.nodeType === 1 && !cal.contains(node)) scan(node);
    }).observe(document.body, { childList: true, subtree: true });
  });
})();

// Anmeldung: beim Absenden vormerken, dass sich die Oberfläche auf der nächsten Seite vom Logo her öffnet (theme.js).
// data-open nimmt den Teilen dieser Seite die Namen für den Seitenwechsel: Sie bleibt als ein Bild unter dem Kreis.
document.addEventListener("submit", (event) => {
  if (event.defaultPrevented || !event.target.matches("[data-oeffnen]")) return;
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  try {
    sessionStorage.setItem("ic-oeffnen", String(Date.now()));
    document.documentElement.dataset.open = "start";
  } catch {
    // ohne Speicher wechselt die Seite wie jede andere
  }
});

// Haken nach dem Bestätigen. Ein Formular mit data-haken merkt beim Absenden vor, dass auf der nächsten
// Seite der Haken einmal gezeichnet wird: jeder .tick der Seite, dazu einer vor der Erfolgsmeldung. Ohne den Vermerk
// stehen die Haken still (was beim Laden schon dasteht, bewegt sich nicht).
(() => {
  const KEY = "icHaken";
  const FRESH_MS = 15000; // älter: die Bestätigung kam nie an, der Vermerk verfällt
  const NS = "http://www.w3.org/2000/svg";
  const tick = () => {
    const svg = document.createElementNS(NS, "svg");
    svg.setAttribute("class", "tick");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(NS, "path");
    path.setAttribute("d", "M3 8.5l3.2 3.2L13 4.8");
    path.setAttribute("pathLength", "1");
    svg.append(path);
    return svg;
  };
  document.addEventListener("submit", (event) => {
    const marked = event.target.closest?.("[data-haken]") || event.submitter?.closest("[data-haken]");
    if (!marked || event.defaultPrevented) return;
    try {
      sessionStorage.setItem(KEY, String(Date.now()));
    } catch {
      // ohne Speicher steht der Haken still
    }
  });
  document.addEventListener("DOMContentLoaded", () => {
    let noted = 0;
    try {
      noted = Number(sessionStorage.getItem(KEY)) || 0;
      sessionStorage.removeItem(KEY);
    } catch {
      return;
    }
    if (Date.now() - noted > FRESH_MS) return;
    const notice = document.querySelector(".notice-ok");
    if (notice && !notice.querySelector(".tick")) notice.prepend(tick(), " ");
    document.querySelectorAll(".tick:not(.tick-still)").forEach((el) => el.classList.add("tick-draw"));
  });
})();

// Filter, die sofort gelten: Ein Feld mit data-auto="submit" sendet sein Formular bei jeder Änderung ab (wie
// form.submit(): ohne Rückfrage und Laufanzeige), eines mit data-auto="go" öffnet die Adresse, die sein Wert nennt.
document.addEventListener("change", (event) => {
  const field = event.target;
  if (!(field instanceof Element) || !field.matches("[data-auto]")) return;
  if (field.dataset.auto === "submit" && field.form) field.form.submit();
  else if (field.dataset.auto === "go" && field.value) window.location.href = field.value;
});

// Komponenten für Alpine. Geladen wird dessen CSP-Build: Er wertet die Ausdrücke der Vorlagen mit einem eigenen
// Parser aus, statt sie als Programmtext auszuführen, und kennt darum nur Vergleiche, Zuweisungen und Aufrufe auf
// dem, was eine Komponente bereitstellt – keine Pfeilfunktionen, keine Anweisungsfolgen, kein document oder window.
// Daraus folgt:
// - x-data nennt in einer Vorlage nur den Namen einer Komponente von hier.
// - Was der Server einer Komponente mitgibt, steht in data-Attributen an ihrem Element (mehrere Angaben als JSON
//   in data-config) oder an dem Element, das den Ausdruck trägt ($el.dataset), nie als Text in einem Ausdruck.
// - Alles, was mehr ist als ein Vergleich oder eine Zuweisung, ist hier eine Methode.
// tests/test_csp.py hält die ersten beiden Regeln fest.
document.addEventListener("alpine:init", () => {
  // eine Komponente mit Angaben vom Server: make(config) bekommt das JSON aus data-config ihres Elements
  const withConfig = (make) => function () {
    return make(JSON.parse(this.$el.dataset.config || "{}"));
  };

  // Seite mit Seitenleiste: „Mehr“ in der Leiste unten öffnet sie am Telefon als Schublade
  // „Neu“ daneben öffnet ein Feld mit dem, was sich anlegen lässt. Offen ist immer nur eines von beiden.
  Alpine.data("icShell", () => ({
    menu: false,
    neu: false,
    mark() {
      document.documentElement.classList.toggle("menu-open", this.menu);
    },
    toggleMenu() {
      this.neu = false;
      this.menu = !this.menu;
    },
    toggleNew() {
      this.menu = false;
      this.neu = !this.neu;
    },
    close() {
      this.menu = false;
      this.neu = false;
    },
  }));

  // Filter über einer Liste: am Telefon öffnet „Filter“ die Felder als Feld von unten (.filters in input.css).
  // Die Seite dahinter rollt solange nicht mit.
  Alpine.data("icSheet", () => ({
    open: false,
    show() {
      this.open = true;
      document.documentElement.classList.add("sheet-lock");
    },
    hide() {
      this.open = false;
      document.documentElement.classList.remove("sheet-lock");
    },
  }));

  // Aufklappmenü („Neu“ über der Seite)
  Alpine.data("icMenu", () => ({ open: false }));

  // Zeitraum von – bis: Der Kalender der Datumsfelder liegt am Ende der Seite, ein Klick darin schließt nichts
  Alpine.data("icPeriod", () => ({
    open: false,
    left: false, // links ist kein Platz: Das Feld schließt mit der linken statt der rechten Kante des Knopfs ab
    toggle() {
      this.left = this.$el.getBoundingClientRect().right < 368;
      this.open = !this.open;
      if (this.open) this.$nextTick(() => this.$refs.von.focus());
    },
    leave(event) {
      if (!event.target.closest("#ic-kalender")) this.open = false;
    },
  }));

  Alpine.data("icTheme", () => ({
    pref: window.icTheme.pref(),
    choose(pref) {
      window.icTheme.set(pref);
      this.pref = pref;
    },
  }));

  // Anmeldung: Hinweis, wenn die Seite ohne HTTPS aufgerufen ist, obwohl die Anwendung es verlangt
  Alpine.data("icPlainHttp", () => ({ plain: window.location.protocol !== "https:" }));

  // Buchung: Die Art bestimmt, welche Felder zu sehen sind; bei einer Miete trägt „Gesamtbetrag“ den Betrag ein
  Alpine.data("icBooking", withConfig((config) => ({
    category: config.category,
    income: config.income,
    mirror() {
      document.getElementById("amount").value = this.$el.value;
    },
  })));

  // Import von Buchungen: zählt die angehakten Zeilen für die Beschriftung des Knopfs
  Alpine.data("icImport", function () {
    return {
      n: Number(this.$el.dataset.picked) || 0,
      count() {
        this.n += this.$el.checked ? 1 : -1;
      },
    };
  });

  // Zähler anlegen: Die Einheit folgt der Art, solange dort nichts Eigenes steht
  Alpine.data("icMeterForm", withConfig((config) => ({
    unit: config.unit,
    units: config.units,
    suggest() {
      if (!this.unit || Object.values(this.units).includes(this.unit)) this.unit = this.units[this.$el.value];
    },
  })));

  // Diagramm mit vielen Reihen (multi_lines in _macros.html): on ist die Reihe unter dem Zeiger, pin die
  // angeklickte; jede Reihe nennt sich in data-key an den Elementen, die auf sie zeigen
  Alpine.data("icSeries", () => ({
    on: null,
    pin: null,
    get cur() {
      return this.on ?? this.pin;
    },
  }));

  // Mieten des Monats: Die Zeile „Zahlung“ einer Miete klappt auf, immer nur eine (data-row an Knopf und Zeile)
  Alpine.data("icRents", () => ({ open: 0 }));

  // Nebenkosten, Schritt „Werte je Wohnung“: Zählerart und Hochrechnung einer Position
  Alpine.data("icNkMeter", function () {
    return { kind: this.$el.dataset.kind || "", scale: this.$el.dataset.scale || "" };
  });

  // Abrechnung nacherfassen: „ein Ergebnis mit dem Vormieter“ (data-key am Haken). Die Zeile des Vormieters nennt
  // in data-rest den Haken, mit dem sie im Ergebnis des Nachmieters aufgeht: Dann ist sie blass und gesperrt.
  Alpine.data("icJoin", withConfig((config) => ({
    join: config.join,
    joined() {
      return this.join[this.$el.closest("[data-rest]").dataset.rest];
    },
  })));

  // Einstellungen, Zugriff auf Häuser: je Haus und Modul eine Stufe ("" kein Recht, r lesen, w bearbeiten). Die
  // Zeile nennt ihr Haus in data-haus, die Zelle ihr Modul in data-modul.
  Alpine.data("icRights", withConfig((config) => ({
    all: config.all,
    top: config.top,
    names: config.names,
    r: config.r,
    house() {
      return this.$el.closest("[data-haus]").dataset.haus;
    },
    module() {
      return this.$el.closest("[data-modul]").dataset.modul;
    },
    level() {
      return this.r[this.house()][this.module()];
    },
    // ein Klick schaltet weiter; Leser nur bis lesen
    step() {
      const h = this.house();
      const m = this.module();
      const v = this.r[h][m];
      this.r[h][m] = v === "" ? "r" : (v === "r" && this.top === "w" ? "w" : "");
    },
    row(v) {
      const h = this.house();
      for (const m in this.r[h]) this.r[h][m] = v;
    },
  })));

  // Speicherorte: Verbindung mit den eingegebenen Werten prüfen, ohne zu speichern
  Alpine.data("icShareTest", withConfig(({ url }) => ({
    busy: false,
    result: null,
    async run(form) {
      this.busy = true;
      this.result = null;
      try {
        const response = await fetch(url, {
          method: "POST",
          headers: { "X-CSRF-Token": document.querySelector('meta[name="csrf-token"]').content, Accept: "application/json" },
          body: new FormData(form),
        });
        const data = await response.json();
        this.result = response.ok ? data : { ok: false, message: data.detail || icText("Prüfung fehlgeschlagen."), folders: [] };
      } catch (error) {
        this.result = { ok: false, message: icText("Keine Antwort von der Anwendung."), folders: [] };
      } finally {
        this.busy = false;
      }
    },
  })));

  // Arbeit eintragen: Eigen- oder Fremdleistung, dazu Rechnung, weitere Dokumente und Verzeichnisse. Was zur Wahl
  // steht, hängt am Haus des gewählten Objekts und wird bei jedem Wechsel neu geholt; gewählt wird aus Listen, kein
  // Pfad ist von Hand einzutragen. Die Wahl steht in versteckten Feldern und geht mit dem Formular ab.
  Alpine.data("icWork", withConfig((config) => ({
    target: config.target,
    external: config.external,
    invoice: config.invoice,
    documents: config.documents,
    folders: config.folders,
    all: false, // auch Ordner, die nicht zum Haus gehören
    choice: { documents: [], folders: [], more: false },
    serial: 0,
    init() {
      this.load();
      this.$watch("target", () => this.load());
      this.$watch("all", () => this.load());
    },
    get house() {
      return config.houses[this.target] || 0;
    },
    // vorhandene Dokumente und Ordner wählen: nur an Häusern mit dem Modul Dokumente (ohne Liste: an allen)
    get picking() {
      return !config.library || config.library.includes(this.house);
    },
    // als Ausgabe buchen: nur an Häusern, an denen der Benutzer Buchungen bearbeitet
    get booking() {
      return !config.bookable || config.bookable.includes(this.house);
    },
    async load() {
      const serial = ++this.serial;
      let found = { documents: [], folders: [], more: false };
      if (this.house) {
        try {
          const response = await fetch(`${config.url}?haus=${this.house}${this.all ? "&alle=1" : ""}`, { headers: { Accept: "application/json" } });
          if (response.ok) found = await response.json();
        } catch (error) { /* ohne Antwort bleibt die Auswahl leer */ }
      }
      if (serial === this.serial) this.choice = found; // eine ältere Antwort überholt die neuere nicht
    },
    picked(field) {
      const found = this.choice.documents.find((entry) => String(entry.id) === field.value);
      field.value = "";
      return found ? { id: found.id, name: found.name } : null;
    },
    pickInvoice(field) {
      const found = this.picked(field);
      if (found) this.invoice = found;
    },
    addDocument(field) {
      const found = this.picked(field);
      if (found && !this.documents.some((entry) => entry.id === found.id)) this.documents.push(found);
    },
    addFolder(field) {
      const found = field.value === "" ? null : this.choice.folders[Number(field.value)];
      field.value = "";
      if (found && !this.folders.some((entry) => entry.root === found.root && entry.folder === found.folder)) this.folders.push(found);
    },
    dropDocument(doc) {
      this.documents = this.documents.filter((other) => other.id !== doc.id);
    },
    dropFolder(folder) {
      this.folders = this.folders.filter((other) => other.root !== folder.root || other.folder !== folder.folder);
    },
    folderHref(folder) {
      return "/dokumente?ort=" + encodeURIComponent(folder.root) + "&pfad=" + encodeURIComponent(folder.folder);
    },
  })));

  // Nebenkostenabrechnung, Schritt „Kosten erfassen“: Die Positionen werden nach jeder Änderung gespeichert, die
  // Vorschau je Wohnung rechnet der Server dabei neu. Reihenfolge, Name, Schlüssel, Betrag und „umlagefähig“ sind
  // frei; eigene Positionen kommen unten dazu.
  Alpine.data("icNk", withConfig((config) => ({
    items: config.items,
    catalog: config.catalog,
    preview: config.preview,
    missing: config.missing,
    state: "saved", // saved | dirty | saving | error
    menu: false, // „Aus dem Katalog“ ist aufgeklappt
    timer: 0,
    serial: 0,
    picking: null,
    found: [],
    term: "",
    init() {
      this.$watch("items", () => this.changed(), { deep: true });
    },
    changed() {
      this.state = "dirty";
      clearTimeout(this.timer);
      this.timer = setTimeout(() => this.save(), 600);
    },
    async save() {
      clearTimeout(this.timer);
      const mine = ++this.serial;
      this.state = "saving";
      try {
        const response = await fetch(config.url, {
          method: "POST",
          headers: { ...csrfHeaders(), Accept: "application/json" },
          body: JSON.stringify({ items: this.items }),
        });
        if (!response.ok) throw new Error();
        const data = await response.json();
        if (mine !== this.serial) return; // inzwischen wurde weiter geändert
        // neue Positionen bekommen ihre Nummer, damit das nächste Speichern sie wiederfindet
        const named = this.items.filter((item) => (item.name || "").trim());
        let touched = false;
        named.forEach((item, index) => {
          if (!item.id && data.ids[index]) { item.id = data.ids[index]; touched = true; }
        });
        this.preview = data.preview;
        this.missing = data.missing;
        if (touched) clearTimeout(this.timer);
        this.$nextTick(() => { if (mine === this.serial) { clearTimeout(this.timer); this.state = "saved"; } });
      } catch (error) {
        this.state = "error";
      }
    },
    add(entry) {
      if (entry) {
        this.items.push({ id: null, name: entry.name, key: entry.key, amount: "", allocable: entry.allocable,
                          document_id: null, document_name: "", cost_type_id: entry.id, booked: "" });
        this.catalog = this.catalog.filter((item) => item.id !== entry.id);
      } else {
        this.items.push({ id: null, name: "", key: "flaeche", amount: "", allocable: true, document_id: null,
                          document_name: "", cost_type_id: null, booked: "" });
        this.$nextTick(() => {
          const fields = this.$root.querySelectorAll("[data-position-name]");
          if (fields.length) fields[fields.length - 1].focus();
        });
      }
    },
    addFromCatalog(entry) {
      this.add(entry);
      this.menu = false;
    },
    remove(index) {
      this.items.splice(index, 1);
    },
    move(index, by) {
      const to = index + by;
      if (to < 0 || to >= this.items.length) return;
      const [item] = this.items.splice(index, 1);
      this.items.splice(to, 0, item);
    },
    get total() {
      let cents = 0;
      for (const item of this.items) {
        if (!item.allocable) continue;
        const raw = String(item.amount || "").replace(/\s|€/g, "");
        const value = raw.includes(",") ? raw.replace(/\./g, "").replace(",", ".") : raw;
        const number = Number(value);
        if (Number.isFinite(number)) cents += Math.round(number * 100);
      }
      return (cents / 100).toLocaleString("de-DE", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + " €";
    },
    // Beleg zu einer Position wählen: Dokumente des Hauses, nach Namen gefiltert
    async pick(item, trigger) {
      this.picking = item;
      this.term = "";
      await this.search();
      icOpenDialog(this.$refs.receipts, trigger);
    },
    async search() {
      try {
        const response = await fetch(`${config.receipts}?q=${encodeURIComponent(this.term)}`, { headers: { Accept: "application/json" } });
        this.found = response.ok ? (await response.json()).items : [];
      } catch (error) {
        this.found = [];
      }
    },
    choose(doc) {
      if (this.picking) {
        this.picking.document_id = doc ? doc.id : null;
        this.picking.document_name = doc ? doc.name : "";
      }
      this.$refs.receipts.close();
    },
    // „Weiter zur Verteilung“: erst speichern, was noch offen ist, dann dem Verweis folgen
    proceed(event) {
      if (this.state === "saved") return;
      event.preventDefault();
      const href = this.$el.href;
      this.save().then(() => {
        window.location.href = href;
      });
    },
  })));
});

// Schnellzugriff: Strg+K (am Mac ⌘K) oder ein Element mit data-quick-open öffnet das Fenster #ic-quick
// (base.html). Ohne Eingabe stehen dort die Reiter der Seitenleiste; beim Tippen kommen die Treffer von
// /schnellzugriff dazu (Häuser, Wohnungen und Mieter, Dokumente). Pfeiltasten wählen, Enter öffnet, Escape schließt.
(() => {
  const dialog = document.getElementById("ic-quick");
  if (!dialog) return;
  const input = dialog.querySelector(".quick-input");
  const list = dialog.querySelector(".quick-list");
  const words = {};
  dialog.querySelectorAll("[data-quick-text]").forEach((part) => { words[part.dataset.quickText] = part.textContent; });
  let pages = null;
  let groups = [];
  let active = 0;
  let timer = 0;
  let serial = 0;

  if (/Mac|iPhone|iPad/.test(navigator.platform || "")) {
    document.querySelectorAll("[data-quick-open] kbd").forEach((kbd) => { kbd.textContent = "⌘K"; });
  }

  // Die Reiter stehen schon in der Seitenleiste: von dort lesen, statt sie ein zweites Mal auszuliefern
  function navPages() {
    if (pages) return pages;
    pages = [];
    const seen = new Set();
    document.querySelectorAll("nav[data-hauptnavigation] a[href]").forEach((link) => {
      if (link.closest(".nav-tree")) return;
      const href = link.getAttribute("href");
      const title = (link.querySelector("span") || link).textContent.trim();
      if (!title || seen.has(href)) return;
      seen.add(href);
      const parent = link.closest("details");
      const above = parent ? parent.querySelector("summary span").textContent.trim() : "";
      pages.push({ title, href, sub: above !== title ? above : "" });
    });
    pages.push({ title: words.account, href: "/konto", sub: "" });
    return pages;
  }

  function items() {
    return Array.from(list.querySelectorAll(".quick-item"));
  }

  function select(index, scroll) {
    const all = items();
    if (!all.length) return;
    active = (index + all.length) % all.length;
    all.forEach((item, i) => item.setAttribute("aria-selected", (i === active).toString()));
    input.setAttribute("aria-activedescendant", all[active].id);
    if (scroll) all[active].scrollIntoView({ block: "nearest" });
  }

  function render() {
    const typed = input.value.trim();
    const parts = typed.toLowerCase().split(/\s+/).filter(Boolean);
    const found = navPages().filter((page) => parts.every((part) => page.title.toLowerCase().includes(part)));
    const shown = [];
    if (found.length) shown.push({ label: words.pages, items: typed ? found.slice(0, 6) : found });
    if (typed.length >= 2) groups.forEach((group) => shown.push(group));
    if (typed && dialog.dataset.search) {
      shown.push({ label: "", items: [{ title: `${words.ask}: „${typed}“`, sub: "",
                                         href: `${dialog.dataset.search}?q=${encodeURIComponent(typed)}` }] });
    }
    list.textContent = "";
    let number = 0;
    shown.forEach((group) => {
      if (group.label) {
        const head = document.createElement("p");
        head.className = "quick-group";
        head.textContent = group.label;
        list.appendChild(head);
      }
      group.items.forEach((item) => {
        const link = document.createElement("a");
        link.className = "quick-item";
        link.id = `ic-quick-${number}`;
        link.href = item.href;
        link.setAttribute("role", "option");
        const index = number;
        link.addEventListener("mousemove", () => { if (active !== index) select(index, false); });
        const title = document.createElement("span");
        title.className = "quick-title";
        title.textContent = item.title;
        link.appendChild(title);
        if (item.sub) {
          const sub = document.createElement("span");
          sub.className = "quick-sub";
          sub.textContent = item.sub;
          link.appendChild(sub);
        }
        list.appendChild(link);
        number += 1;
      });
    });
    if (!number) {
      const none = document.createElement("p");
      none.className = "quick-none";
      none.textContent = words.none;
      list.appendChild(none);
      input.removeAttribute("aria-activedescendant");
      return;
    }
    select(0, false);
    list.scrollTop = 0;
  }

  function load() {
    const typed = input.value.trim();
    const mine = ++serial; // eine ältere Antwort überschreibt keine neuere
    if (typed.length < 2) return;
    fetch(`/schnellzugriff?q=${encodeURIComponent(typed)}`, { headers: { Accept: "application/json" } })
      .then((response) => (response.ok ? response.json() : { groups: [] }))
      .then((data) => {
        if (mine !== serial || !dialog.open) return;
        groups = data.groups || [];
        render();
      })
      .catch(() => {});
  }

  function open() {
    if (dialog.open) return;
    input.value = "";
    groups = [];
    render();
    dialog.showModal();
    input.focus();
  }

  input.addEventListener("input", () => {
    if (input.value.trim().length < 2) { groups = []; serial += 1; }
    render();
    clearTimeout(timer);
    timer = setTimeout(load, 140);
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      select(active + (event.key === "ArrowDown" ? 1 : -1), true);
    } else if (event.key === "Enter") {
      event.preventDefault();
      const chosen = items()[active];
      if (chosen) window.location.assign(chosen.href);
    }
  });
  document.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "k") {
      event.preventDefault();
      if (dialog.open) dialog.close(); else open();
    }
  });
  document.addEventListener("click", (event) => {
    if (event.target.closest("[data-quick-open]")) {
      event.preventDefault();
      open();
    } else if (event.target === dialog || event.target.closest("[data-quick-close]")) {
      dialog.close();
    }
  });
})();

// Reiter und Filter: Wie in der Seitenleiste wandert die Fläche hinter dem gewählten Punkt vom alten zum
// neuen, statt umzuspringen. Gilt für jede Leiste aus Chips (.chip / .chip-on) und für Umschalter (.view-switch),
// ohne dass die Vorlage etwas dazu sagt: Eine Leiste ist das Element, in dem die Punkte nebeneinander stehen.
// - Wechsel auf derselben Seite (Filter, Auswahl im Formular): Ein Punkt verliert die Markierung, ein anderer
//   bekommt sie – die Fläche gleitet zwischen beiden.
// - Wechsel mit Laden einer Seite (Reiter, Filter als Verweis): Beim Verlassen merkt sich die Seite je Leiste, wo
//   der gewählte Punkt stand; die neue Seite lässt die Fläche von dort kommen. Leisten erkennen sich an ihren
//   Beschriftungen wieder, auch wenn die Reiter auf verschiedenen Adressen liegen.
// Sind mehrere Punkte gewählt (Mehrfachauswahl), bewegt sich nichts. Bei „Bewegung reduzieren“ ebenso.
(() => {
  const KEY = "ic-gleiten";
  const ITEM = ".chip, .view-switch";
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)");
  const main = document.getElementById("inhalt");
  if (!main || !Element.prototype.animate) return;
  const chosen = new WeakMap(); // Leiste → zuletzt gewählter Punkt
  const running = new WeakMap(); // Leiste → Aufräumen der laufenden Bewegung

  const isItem = (el) => el.nodeType === 1 && el.matches(ITEM);
  const isOn = (el) => el.classList.contains("chip-on") || el.classList.contains("view-switch-on");
  const items = (bar) => Array.from(bar.children).filter(isItem);
  // der eine gewählte Punkt der Leiste, sonst nichts (keiner oder mehrere)
  function current(bar) {
    const on = items(bar).filter(isOn);
    return on.length === 1 ? on[0] : null;
  }
  function bars() {
    const found = new Set();
    main.querySelectorAll(ITEM).forEach((el) => found.add(el.parentElement));
    return Array.from(found);
  }
  // Woran sich eine Leiste auf der nächsten Seite wiedererkennt: ihre Beschriftungen ohne Zähler
  function signature(bar) {
    return items(bar).map((el) => el.textContent.replace(/[\d·.,]+/g, "").replace(/\s+/g, " ").trim()).join("|");
  }
  // Platz eines Punkts innerhalb seiner Leiste
  function place(bar, el) {
    const outer = bar.getBoundingClientRect();
    const box = el.getBoundingClientRect();
    return { x: box.left - outer.left - bar.clientLeft + bar.scrollLeft, y: box.top - outer.top - bar.clientTop + bar.scrollTop,
      w: box.width, h: box.height };
  }
  const frame = (p) => ({ left: `${p.x}px`, top: `${p.y}px`, width: `${p.w}px`, height: `${p.h}px` });

  function glide(bar, from, to) {
    if (reduce.matches || !to.isConnected || !bar.offsetParent) return;
    if (running.has(bar)) running.get(bar)();
    const end = place(bar, to);
    if (Math.abs(from.x - end.x) < 1 && Math.abs(from.y - end.y) < 1 && Math.abs(from.w - end.w) < 1) return;
    const off = items(bar).find((el) => el !== to && !isOn(el));
    if (!off) return;
    const on = getComputedStyle(to);
    const plain = getComputedStyle(off);
    const pill = document.createElement("span");
    pill.className = "glide-pill";
    pill.setAttribute("aria-hidden", "true");
    Object.assign(pill.style, frame(end), { borderRadius: on.borderRadius, borderWidth: on.borderTopWidth,
      borderColor: on.borderTopColor, backgroundColor: on.backgroundColor });
    const fixed = getComputedStyle(bar).position === "static";
    if (fixed) bar.style.position = "relative";
    // Bis die Fläche ankommt, sieht das Ziel aus wie die anderen Punkte; seine Schrift ist schon die gewählte
    to.style.backgroundColor = plain.backgroundColor;
    to.style.borderColor = plain.borderTopColor;
    bar.append(pill);
    let over = false;
    const done = () => {
      if (over) return;
      over = true;
      running.delete(bar);
      pill.remove();
      to.style.backgroundColor = "";
      to.style.borderColor = "";
      if (fixed) bar.style.position = "";
      [to, bar].forEach((el) => { if (!el.getAttribute("style")) el.removeAttribute("style"); });
    };
    running.set(bar, done);
    pill.animate([frame(from), frame(end)], { duration: 220, easing: "cubic-bezier(0.3, 0.7, 0.2, 1)" }).finished.then(done, done);
  }

  // Seite geladen: Stand der vorigen Seite holen (nur frisch, nur einmal) und die Fläche von dort kommen lassen
  let before = {};
  try {
    const kept = JSON.parse(sessionStorage.getItem(KEY) || "null");
    sessionStorage.removeItem(KEY);
    if (kept && Date.now() - kept.t < 5000) before = kept.bars || {};
  } catch (e) { /* ohne Speicher springt die Markierung wie bisher */ }
  bars().forEach((bar) => {
    const on = current(bar);
    chosen.set(bar, on);
    const from = on && before[signature(bar)];
    if (!from) return;
    // Kommt der Inhalt der Seite gerade herein (html[data-enter]), bleibt die Leiste dabei stehen
    for (let el = bar; el && el !== main; el = el.parentElement) {
      if (getComputedStyle(el).animationName !== "none") {
        el.style.animation = "none";
        setTimeout(() => { el.style.animation = ""; }, 1100);
      }
    }
    glide(bar, { x: from[0], y: from[1], w: from[2], h: from[3] }, on);
  });
  window.addEventListener("pagehide", () => {
    const kept = {};
    bars().forEach((bar) => {
      const on = current(bar);
      if (!on || !bar.offsetParent) return;
      const p = place(bar, on);
      kept[signature(bar)] = [p.x, p.y, p.w, p.h].map((n) => Math.round(n * 10) / 10);
    });
    try {
      sessionStorage.setItem(KEY, JSON.stringify({ t: Date.now(), bars: kept }));
    } catch (e) { /* siehe oben */ }
  });

  // Auf derselben Seite: Wechselt in einer Leiste der gewählte Punkt, gleitet die Fläche vom alten zum neuen
  let waiting = new Set();
  function settle() {
    const changed = waiting;
    waiting = new Set();
    changed.forEach((bar) => {
      if (!bar.isConnected) return;
      const on = current(bar);
      const was = chosen.get(bar);
      chosen.set(bar, on);
      if (on && was && was !== on && was.isConnected && was.parentElement === bar) glide(bar, place(bar, was), on);
    });
  }
  new MutationObserver((records) => {
    const first = !waiting.size;
    records.forEach((record) => {
      if (record.type === "attributes") {
        if (isItem(record.target)) waiting.add(record.target.parentElement);
      } else {
        // neue Punkte (Leisten, die erst das Skript der Seite füllt): merken, was gewählt ist, ohne Bewegung
        record.addedNodes.forEach((node) => {
          if (node.nodeType !== 1 || node.classList.contains("glide-pill")) return;
          const fresh = isItem(node) ? [node] : Array.from(node.querySelectorAll(ITEM));
          fresh.forEach((el) => { if (!chosen.has(el.parentElement)) chosen.set(el.parentElement, current(el.parentElement)); });
        });
      }
    });
    if (first && waiting.size) requestAnimationFrame(settle);
  }).observe(main, { subtree: true, childList: true, attributes: true, attributeFilter: ["class"] });
})();

// Drucken: Jede Seite ist ein Bericht (Stile unter „Druck“ in input.css). Vor dem Druck steht im Kopf, was gefiltert
// ist; Verweise, die nur bedienen, fehlen auf dem Papier. Listen mit mehreren Seiten lädt ?druck=1 vollständig.
(() => {
  const ACTIONS = new Set(["Ändern", "Bearbeiten", "Löschen", "Entfernen", "CSV", "Einzelheiten", "Zurück", "PDF ansehen"]);
  const text = (el) => (el ? el.textContent.replace(/\s+/g, " ").trim() : "");
  function chosen(control) {
    if (control.tagName === "SELECT") return control.value ? text(control.selectedOptions[0]) : "";
    if (control.type === "checkbox" || control.type === "radio") return control.checked ? "ja" : "";
    if (["hidden", "submit", "button", "file"].includes(control.type)) return "";
    const iso = /^(\d{4})-(\d{2})-(\d{2})$/.exec(control.value);
    return iso ? `${iso[3]}.${iso[2]}.${iso[1]}` : control.value.trim();
  }
  function prepare() {
    const main = document.getElementById("inhalt");
    if (!main) return;
    const parts = [];
    main.querySelectorAll('form[method="get" i]').forEach((form) => {
      Array.from(form.elements).forEach((control) => {
        const value = control.name ? chosen(control) : "";
        const label = text(control.labels && control.labels[0]) || control.getAttribute("aria-label") || "";
        if (value && label) parts.push(`${label}: ${value}`);
      });
    });
    const line = main.querySelector("[data-print-filter]");
    if (line) {
      line.textContent = parts.join(" · ");
      line.hidden = !parts.length;
    }
    // Eingabeformulare neben einer Liste und zum Hochladen gehören nicht in den Bericht; eine Seite, die nur
    // Formular ist, bleibt
    const listed = Boolean(main.querySelector(".data-table"));
    main.querySelectorAll('form[method="post" i]').forEach((form) => {
      if (form.querySelector("table") || !(listed || form.querySelector('input[type="file"]'))) return;
      const row = form.closest("tr");
      if (row) {
        if (row.cells.length === 1) row.dataset.printSkip = "";
        return;
      }
      form.dataset.printSkip = "";
      const card = form.closest(".card");
      if (!card || card === form) return;
      const titles = Array.from(card.querySelectorAll("h2, h3")).filter((el) => !form.contains(el));
      const rest = text(card).length - text(form).length - titles.reduce((sum, el) => sum + text(el).length, 0);
      if (rest <= 0) card.dataset.printSkip = "";
    });
    main.querySelectorAll("a, summary").forEach((el) => {
      if (ACTIONS.has(text(el)) || /^alle [\d.]+$/.test(text(el))) el.dataset.printSkip = "";
    });
  }
  window.addEventListener("beforeprint", prepare);
  const here = new URL(window.location.href);
  document.addEventListener("click", (event) => {
    if (!event.target.closest("[data-print]")) return;
    if (document.querySelector("#inhalt [data-pager]") && !here.searchParams.has("druck")) {
      here.searchParams.set("druck", "1");
      window.location.replace(here.toString());
      return;
    }
    window.print();
  });
  // vollständig geladene Liste: gleich drucken, danach zurück auf die Seite der Liste, von der es kam
  if (here.searchParams.get("druck") === "1") {
    window.addEventListener("afterprint", () => {
      here.searchParams.delete("druck");
      window.location.replace(here.toString());
    });
    window.addEventListener("load", () => window.setTimeout(() => window.print(), 300));
  }
})();

// Lange Listen am Telefon: Eine Tabelle mit data-more="25" zeigt dort zuerst so viele Einträge, „Mehr laden“ darunter
// die nächsten. Die Zeilen stehen alle in der Seite – ab Tabletbreite und auf Papier sind sie zu sehen wie bisher.
// Überschriften von Gruppen (.group-row, Monate) erscheinen mit ihrer ersten Zeile.
(() => {
  const narrow = window.matchMedia("(width < 48rem)");
  const lists = [];
  function apply(list) {
    const limit = narrow.matches && !list.all ? list.shown : Infinity;
    let count = 0;
    let head = null;
    for (const row of list.rows) {
      if (row.classList.contains("group-row")) {
        head = row;
        row.hidden = true;
        continue;
      }
      count += 1;
      row.hidden = count > limit;
      if (!row.hidden && head) {
        head.hidden = false;
        head = null;
      }
    }
    const left = Math.max(0, list.total - limit);
    list.box.hidden = !left;
    list.note.textContent = `${Math.min(limit, list.total)} ${icText("von")} ${list.total}`;
  }
  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("table[data-more]").forEach((table) => {
      const step = Number(table.dataset.more) || 25;
      const rows = Array.from(table.tBodies).flatMap((body) => Array.from(body.rows));
      const total = rows.filter((row) => !row.classList.contains("group-row")).length;
      if (total <= step) return;
      const box = document.createElement("div");
      box.className = "more-row";
      box.dataset.printSkip = "";
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn btn-quiet w-full";
      const note = document.createElement("span");
      note.className = "font-normal text-muted";
      button.append(icText("Mehr laden"), note);
      box.append(button);
      (table.closest(".table-wrap") || table).after(box);
      const list = { rows, total, step, shown: step, all: false, box, note };
      button.addEventListener("click", () => {
        list.shown += list.step;
        apply(list);
      });
      lists.push(list);
      apply(list);
    });
    // ein Ziel in der Adresse (#…) in einer verborgenen Zeile: alles zeigen
    const target = location.hash.length > 1 ? document.getElementById(decodeURIComponent(location.hash.slice(1))) : null;
    lists.forEach((list) => {
      if (target && list.rows.some((row) => row.contains(target))) {
        list.all = true;
        apply(list);
        target.scrollIntoView();
      }
    });
  });
  narrow.addEventListener("change", () => lists.forEach(apply));
  window.addEventListener("beforeprint", () => lists.forEach((list) => { list.all = true; apply(list); }));
})();

// Breite Tabellen und Reihen zum Wischen am Telefon: Solange rechts noch etwas folgt, läuft der Rand aus
// (.more-right, input.css). Der gewählte Punkt einer Reihe aus Chips oder Reitern steht beim Laden im Bild.
(() => {
  const narrow = window.matchMedia("(width < 48rem)");
  const mark = (box) => box.classList.toggle("more-right", narrow.matches && box.scrollWidth - box.clientWidth - box.scrollLeft > 4);
  function scan() {
    document.querySelectorAll("#inhalt .table-wrap").forEach((box) => {
      if (!box.icWisch) {
        box.icWisch = true;
        box.addEventListener("scroll", () => mark(box), { passive: true });
      }
      mark(box);
    });
  }
  document.addEventListener("DOMContentLoaded", () => {
    scan();
    document.querySelectorAll("#inhalt :is(.chip-row, .tabs)").forEach((bar) => {
      const on = bar.querySelector(":scope > .chip-on");
      if (!on || bar.scrollWidth <= bar.clientWidth) return;
      const box = bar.getBoundingClientRect();
      const item = on.getBoundingClientRect();
      if (item.left < box.left + 16 || item.right > box.right - 16) bar.scrollLeft += item.left - box.left - (box.width - item.width) / 2;
    });
  });
  window.addEventListener("load", scan);
  window.addEventListener("resize", scan);
  narrow.addEventListener("change", scan);
})();

// Beleg fotografieren (data-foto am Dateifeld mit capture): Der Knopf daneben nennt danach den Namen der Aufnahme.
document.addEventListener("change", (event) => {
  const field = event.target;
  if (!(field instanceof HTMLInputElement) || field.type !== "file" || !field.dataset.foto) return;
  const note = document.getElementById(field.dataset.foto);
  if (note) note.textContent = field.files.length ? field.files[0].name : "";
});

// Ohne Verbindung: Ein kleiner Service Worker (/sw.js) zeigt dann statt der Fehlerseite des Browsers die Seite
// „Keine Verbindung“. Er hebt sonst nichts auf – Seiten mit Daten kommen immer vom Server.
if ("serviceWorker" in navigator && window.isSecureContext) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  });
}
