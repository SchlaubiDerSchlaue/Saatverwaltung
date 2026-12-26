(function () {
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      var text = form.getAttribute("data-confirm") || "Wirklich fortfahren?";
      if (!window.confirm(text)) event.preventDefault();
    });
  });

  document.querySelectorAll("[data-datei]").forEach(function (input) {
    input.addEventListener("change", function () {
      var label = document.querySelector("[data-datei-name='" + input.id + "']");
      if (!label) return;
      label.textContent = input.files && input.files[0] ? input.files[0].name : "Keine Datei gewählt";
    });
  });
})();

function csrfToken() {
  var meta = document.querySelector("meta[name='csrf-token']");
  return meta ? meta.getAttribute("content") : "";
}

function vorschlaegeUebernehmen(data) {
  if (data.name) document.getElementById("name").value = data.name;
  if (data.sorte) document.getElementById("sorte").value = data.sorte;
  if (data.herkunft) document.getElementById("herkunft").value = data.herkunft;
  if (data.ablaufdatum) document.getElementById("ablaufdatum").value = data.ablaufdatum;
  if (data.menge) document.getElementById("menge").value = data.menge;
  if (data.einheit) document.getElementById("einheit").value = data.einheit;
}

function zeigeVorschlag(data) {
  var box = document.getElementById("vorschlag-box");
  if (!box) return;
  box.classList.remove("d-none");
  box.dataset.vorschlag = JSON.stringify(data);
  var liste = document.getElementById("vorschlag-felder");
  var zeilen = [];
  if (data.name) zeilen.push("Name: " + data.name);
  if (data.sorte) zeilen.push("Sorte: " + data.sorte);
  if (data.herkunft) zeilen.push("Herkunft: " + data.herkunft);
  if (data.ablaufdatum) zeilen.push("Ablaufmonat: " + data.ablaufdatum);
  if (data.menge) zeilen.push("Menge: " + data.menge);
  if (data.einheit) zeilen.push("Einheit: " + data.einheit);
  liste.textContent = zeilen.length ? zeilen.join(" · ") : "Keine sicheren Feldvorschläge. Bitte den Rohtext prüfen und selbst eintragen.";
  var roh = document.getElementById("ocr-text-content");
  var rohBox = document.getElementById("ocr-result-box");
  if (roh && data.ocr_text) {
    roh.textContent = data.ocr_text;
    if (rohBox) rohBox.classList.remove("d-none");
  }
}

document.addEventListener("click", function (event) {
  if (event.target && event.target.id === "vorschlag-uebernehmen") {
    var box = document.getElementById("vorschlag-box");
    if (!box || !box.dataset.vorschlag) return;
    vorschlaegeUebernehmen(JSON.parse(box.dataset.vorschlag));
  }
});

(function () {
  var lightbox = document.getElementById("foto-lightbox");
  if (!lightbox) return;

  var bild = document.getElementById("foto-lightbox-bild");
  var unterschrift = document.getElementById("foto-lightbox-unterschrift");
  var schliessenBtn = lightbox.querySelector(".foto-lightbox-schliessen");
  var zurueckBtn = lightbox.querySelector(".foto-lightbox-zurueck");
  var weiterBtn = lightbox.querySelector(".foto-lightbox-weiter");
  var fotos = [];
  var index = 0;
  var letzterFokus = null;

  function fotoSichtbar(el) {
    if (!el || !el.getAttribute("src") || el.classList.contains("d-none")) return false;
    return el.getClientRects().length > 0;
  }

  function sichtbareFotos() {
    return Array.prototype.filter.call(document.querySelectorAll("img.foto-zoom"), fotoSichtbar);
  }

  function zeigeFoto(neuIndex) {
    if (!fotos.length) return;
    index = (neuIndex + fotos.length) % fotos.length;
    var aktuell = fotos[index];
    bild.src = aktuell.currentSrc || aktuell.src;
    bild.alt = aktuell.alt || "Vergrößertes Foto";
    unterschrift.textContent = aktuell.getAttribute("data-unterschrift") || aktuell.alt || "";
    var mehrere = fotos.length > 1;
    zurueckBtn.hidden = !mehrere;
    weiterBtn.hidden = !mehrere;
  }

  function oeffnen(startFoto) {
    fotos = sichtbareFotos();
    var start = fotos.indexOf(startFoto);
    if (start < 0) return;
    letzterFokus = document.activeElement;
    zeigeFoto(start);
    lightbox.hidden = false;
    lightbox.setAttribute("aria-hidden", "false");
    document.body.classList.add("foto-lightbox-offen");
    schliessenBtn.focus();
  }

  function schliessen() {
    if (lightbox.hidden) return;
    lightbox.hidden = true;
    lightbox.setAttribute("aria-hidden", "true");
    document.body.classList.remove("foto-lightbox-offen");
    bild.removeAttribute("src");
    if (letzterFokus && typeof letzterFokus.focus === "function") letzterFokus.focus();
  }

  document.addEventListener("click", function (event) {
    var ziel = event.target;
    if (!ziel || !ziel.closest) return;
    if (ziel.closest("button, a, input, label, form, select, textarea")) return;
    var foto = ziel.closest("img.foto-zoom");
    if (!foto || !fotoSichtbar(foto)) return;
    event.preventDefault();
    oeffnen(foto);
  });

  document.addEventListener("keydown", function (event) {
    var foto = event.target && event.target.closest ? event.target.closest("img.foto-zoom") : null;
    if (foto && (event.key === "Enter" || event.key === " ")) {
      event.preventDefault();
      oeffnen(foto);
      return;
    }
    if (lightbox.hidden) return;
    if (event.key === "Escape") {
      event.preventDefault();
      schliessen();
    } else if (event.key === "ArrowLeft") {
      event.preventDefault();
      zeigeFoto(index - 1);
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      zeigeFoto(index + 1);
    }
  });

  schliessenBtn.addEventListener("click", function (event) {
    event.stopPropagation();
    schliessen();
  });
  zurueckBtn.addEventListener("click", function (event) {
    event.stopPropagation();
    zeigeFoto(index - 1);
  });
  weiterBtn.addEventListener("click", function (event) {
    event.stopPropagation();
    zeigeFoto(index + 1);
  });
  lightbox.addEventListener("click", function (event) {
    if (event.target === lightbox) schliessen();
  });
})();
