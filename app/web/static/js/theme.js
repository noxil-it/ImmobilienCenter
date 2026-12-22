// Dieses Skript steht ohne defer im <head> (base.html) und läuft damit vor dem ersten Zeichnen. Die
// Content-Security-Policy lässt kein Skript in der Seite selbst zu; was base.html ihm mitgibt, steht als
// data-Attribut an seinem <script>.

// Farbmodus: System (Vorgabe), Hell oder Dunkel. Zuerst, vor dem ersten Zeichnen: die Wahl aus dem Benutzerprofil
// (data-theme-pref), sonst die im Browser gemerkte, sonst das System. Ebenso die eingeklappte Seitenleiste, wenn
// jemand angemeldet ist (data-side): Der Browser merkt sie sich, und sie soll nicht erst breit aufblitzen.
(function () {
  var root = document.documentElement;
  var given = document.currentScript ? document.currentScript.dataset : {};
  var pref = given.themePref || "";
  try {
    if (pref) localStorage.setItem("ic-theme", pref);
    else pref = localStorage.getItem("ic-theme");
  } catch (e) {
    /* privater Modus: es gilt das Profil, sonst das System */
  }
  if (pref !== "light" && pref !== "dark") pref = "system";
  root.dataset.themePref = pref;
  root.dataset.theme = pref === "system" ? (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light") : pref;
  if (!("side" in given)) return;
  try {
    if (localStorage.getItem("ic-side") === "schmal") root.dataset.side = "schmal";
  } catch (e) {
    /* ohne Speicher steht die Leiste breit da */
  }
})();

// Öffnen nach der Anmeldung: Die Oberfläche geht einmal als Kreis vom Logo her auf (html[data-open] in input.css).
// Das Formular der Anmeldung merkt es beim Absenden vor (data-oeffnen, app.js). Nur die nächste Seite löst den Vermerk
// ein, und nur, wenn dort jemand angemeldet ist (data-side): nicht nach einem falschen Kennwort, nicht beim nächsten
// Aufruf der Startseite, nicht bei „Bewegung reduzieren“.
// - „bild“: Der Browser blendet zwischen den Seiten über; der Kreis gibt die neue über der Anmeldung frei.
// - „seite“: Er kann das nicht; der Kreis öffnet die Seite über ihrer Hintergrundfarbe.
(function () {
  var KEY = "ic-oeffnen";
  var root = document.documentElement;
  var inside = document.currentScript && "side" in document.currentScript.dataset;
  var noted = 0;
  try {
    noted = +sessionStorage.getItem(KEY) || 0;
    sessionStorage.removeItem(KEY);
  } catch (e) {
    /* ohne Speicher steht die Seite sofort da */
  }
  if (!inside || Date.now() - noted > 15000 || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  root.dataset.open = "seite";
  window.addEventListener("pagereveal", function (event) {
    if (event.viewTransition && root.dataset.open) root.dataset.open = "bild";
  });
  // später als das Ende von data-enter (unten), sonst kämen die Blöcke danach noch einmal herein
  document.addEventListener("DOMContentLoaded", function () {
    setTimeout(function () {
      delete root.dataset.open;
    }, 1300);
  });
})();

// Danach: dem System folgen, solange „System“ gewählt ist, und eine neue Wahl speichern, im Browser für den
// schnellen Start und, wenn jemand angemeldet ist, im Benutzerprofil, damit sie auf jedem Gerät gilt.
(function () {
  var KEY = "ic-theme";
  var root = document.documentElement;
  // Laden einer Seite: Beim Wechsel auf eine andere Seite kommt der Inhalt einmal Block für Block herein
  // (html[data-enter] in input.css). Nicht beim Neuladen, bei „Zurück“ und wenn die Seite dieselbe bleibt
  // (Speichern, Suchen, Blättern): Dort stünde die Bewegung nur im Weg. Nach einer Sekunde ist das Merkmal wieder
  // weg, damit nichts noch einmal hereinkommt, das später aufklappt.
  try {
    var entry = performance.getEntriesByType("navigation")[0];
    var from = document.referrer ? new URL(document.referrer).pathname : "";
    if ((!entry || entry.type === "navigate") && from !== location.pathname) {
      root.dataset.enter = "1";
      document.addEventListener("DOMContentLoaded", function () {
        setTimeout(function () {
          delete root.dataset.enter;
        }, 1000);
      });
    }
  } catch (e) {
    /* ohne diese Angaben steht die Seite sofort da */
  }
  var system = window.matchMedia("(prefers-color-scheme: dark)");
  function apply(pref) {
    root.dataset.themePref = pref;
    root.dataset.theme = pref === "system" ? (system.matches ? "dark" : "light") : pref;
  }
  // wechselt das System, während die Seite offen ist, wechselt sie mit
  system.addEventListener("change", function () {
    if (root.dataset.themePref === "system") apply("system");
  });

  window.icTheme = {
    pref: function () {
      return root.dataset.themePref || "system";
    },
    set: function (pref) {
      if (["system", "light", "dark"].indexOf(pref) < 0) return;
      apply(pref);
      try {
        localStorage.setItem(KEY, pref);
      } catch (e) {
        /* privater Modus: Wahl gilt nur für diese Seite */
      }
      var token = (document.querySelector('meta[name="csrf-token"]') || {}).content;
      if (!token) return; // nicht angemeldet
      fetch("/konto/farbmodus", {
        method: "POST",
        headers: { "X-CSRF-Token": token, "Content-Type": "application/x-www-form-urlencoded" },
        body: "theme=" + pref,
      }).catch(function () {
        /* ohne Verbindung bleibt die Wahl im Browser */
      });
    },
  };
})();

// Seitenleiste, die rollt (niedriges Fenster, Verwaltung aufgeklappt; B-66): Das läuft, sobald die Leiste ganz im
// Dokument steht (siehe unten), also vor dem ersten Bild der Seite. Erst app.js wäre zu spät: Der Seitenwechsel
// misst die Markierung beim ersten Bild; rollt die Leiste danach, fliegt die Markierung quer durch die Leiste und
// die Punkte rutschen unter dem Zeiger weg.
// - Die Leiste steht nach dem Wechsel dort, wo sie vorher stand; nur wenn der gewählte Punkt dann nicht in Sicht
//   ist, rollt sie ihn herein.
// - Liegt die Markierung nicht ganz im sichtbaren Teil der Leiste, nimmt sie am Seitenwechsel nicht teil. Sonst
//   zeichnet der Browser sie für die Dauer des Wechsels ungekürzt über Logo oder Fußbereich.
window.icNavScroll = function (nav) {
  if (!nav) return;
  var KEY = "ic-nav-y";
  try {
    var y = sessionStorage.getItem(KEY);
    if (y) nav.scrollTop = +y;
  } catch (e) {
    /* ohne Speicher beginnt die Leiste oben */
  }
  // gewählt: der Punkt im Baum (Prozesse), sonst der Reiter oder Unterpunkt
  var on = nav.querySelector(".tree-link-on") || nav.querySelector("[aria-current]");
  if (on) {
    var item = on.getBoundingClientRect();
    var box = nav.getBoundingClientRect();
    if (item.height && item.top < box.top) nav.scrollTop -= box.top - item.top;
    else if (item.height && item.bottom > box.bottom) nav.scrollTop += item.bottom - box.bottom;
  }
  function pill() {
    var mark = nav.querySelector(".nav-pill");
    if (!mark) return;
    var m = mark.getBoundingClientRect();
    var box = nav.getBoundingClientRect();
    var inside = !m.height || box.height === nav.scrollHeight || (m.top >= box.top - 2 && m.bottom <= box.bottom + 2);
    mark.style.viewTransitionName = inside ? "" : "none";
  }
  pill();
  // die alte Seite: unmittelbar bevor der Browser ihr Bild für den Wechsel nimmt
  window.addEventListener("pageswap", pill);
  window.addEventListener("pagehide", function () {
    try {
      sessionStorage.setItem(KEY, nav.scrollTop);
    } catch (e) {
      /* siehe oben */
    }
  });
};

// Aufruf, sobald der Browser die Leiste fertig gelesen hat: Ein MutationObserver meldet sich nach jedem Stück, das
// der Parser einfügt, und noch bevor es gezeichnet wird. Fertig ist die Leiste, wenn nach ihrem <aside> etwas folgt.
(function () {
  var done = false;
  function run() {
    if (done) return;
    var nav = document.querySelector("aside nav[data-hauptnavigation]");
    var side = nav && nav.closest("aside");
    if (!side || (!side.nextElementSibling && document.readyState === "loading")) return;
    done = true;
    if (seen) seen.disconnect();
    window.icNavScroll(nav);
  }
  var seen = window.MutationObserver ? new MutationObserver(run) : null;
  if (seen) seen.observe(document.documentElement, { childList: true, subtree: true });
  // Seiten ohne Leiste (Anmeldung): nichts mehr zu beobachten
  document.addEventListener("DOMContentLoaded", function () {
    run();
    if (seen) seen.disconnect();
  });
})();
