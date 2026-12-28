(function () {
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      var text = form.getAttribute("data-confirm") || "Wirklich fortfahren?";
      if (!window.confirm(text)) event.preventDefault();
    });
  });

  document.querySelectorAll("[data-kopieren]").forEach(function (button) {
    button.addEventListener("click", function () {
      var feld = document.getElementById(button.getAttribute("data-kopieren"));
      if (!feld) return;
      feld.select();
      var fertig = function () {
        button.textContent = "Kopiert";
        window.setTimeout(function () { button.textContent = "Kopieren"; }, 1600);
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(feld.value).then(fertig).catch(fertig);
      } else {
        fertig();
      }
    });
  });

  document.querySelectorAll("[data-datei]").forEach(function (input) {
    input.addEventListener("change", function () {
      var label = document.querySelector("[data-datei-name='" + input.id + "']");
      if (label) {
        label.textContent = input.files && input.files[0] ? input.files[0].name : "Keine Datei gewählt";
      }
      var vorschauId = input.getAttribute("data-vorschau");
      if (!vorschauId) return;
      var preview = document.getElementById(vorschauId);
      if (!preview || !input.files || !input.files[0]) return;
      var reader = new FileReader();
      reader.onload = function (e) {
        preview.src = e.target.result;
        preview.classList.remove("d-none");
      };
      reader.readAsDataURL(input.files[0]);
    });
  });

  function dateiUebernehmen(ziel, quelle) {
    if (!ziel || !quelle || !quelle.files || !quelle.files.length) return false;
    try {
      var transfer = new DataTransfer();
      for (var i = 0; i < quelle.files.length; i += 1) {
        transfer.items.add(quelle.files[i]);
      }
      ziel.files = transfer.files;
    } catch (fehler) {
      return false;
    }
    ziel.dispatchEvent(new Event("change", { bubbles: true }));
    quelle.value = "";
    return true;
  }

  document.querySelectorAll("[data-foto-wahl]").forEach(function (wahl) {
    var ziel = wahl.querySelector(".foto-wahl-datei");
    var aktionen = wahl.querySelector("[data-foto-wahl-aktionen]");
    var kamera = wahl.querySelector("[data-foto-kamera]");
    var galerie = wahl.querySelector("[data-foto-galerie]");
    if (!ziel || !aktionen || !kamera || !galerie) return;

    aktionen.hidden = false;
    wahl.classList.add("foto-wahl-bereit");
    if (ziel.hasAttribute("data-foto-pflicht")) {
      ziel.required = false;
    }

    wahl.querySelectorAll("[data-foto-quelle]").forEach(function (button) {
      button.addEventListener("click", function () {
        var quelle = button.getAttribute("data-foto-quelle") === "kamera" ? kamera : galerie;
        quelle.click();
      });
    });

    kamera.addEventListener("change", function () {
      if (!dateiUebernehmen(ziel, kamera)) {
        wahl.classList.remove("foto-wahl-bereit");
        ziel.hidden = false;
      }
    });
    galerie.addEventListener("change", function () {
      if (!dateiUebernehmen(ziel, galerie)) {
        wahl.classList.remove("foto-wahl-bereit");
        ziel.hidden = false;
      }
    });

    var form = wahl.closest("form");
    if (form && ziel.hasAttribute("data-foto-pflicht")) {
      form.addEventListener("submit", function (event) {
        if (ziel.files && ziel.files[0]) return;
        event.preventDefault();
        window.alert("Bitte ein Foto auswählen.");
      });
    }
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

function fotoZoomElemente() {
  return {
    lage: document.getElementById("foto-zoom"),
    bild: document.getElementById("foto-zoom-bild"),
    schliessen: document.getElementById("foto-zoom-schliessen"),
  };
}

function oeffneFotoZoom(quelle, alt) {
  var teile = fotoZoomElemente();
  if (!teile.lage || !teile.bild || !quelle) return;
  teile.bild.src = quelle;
  teile.bild.alt = alt || "Vergrößertes Foto";
  teile.lage.hidden = false;
  teile.lage.classList.remove("d-none");
  document.body.style.overflow = "hidden";
  if (teile.schliessen) teile.schliessen.focus();
}

function schliesseFotoZoom() {
  var teile = fotoZoomElemente();
  if (!teile.lage || !teile.bild) return;
  teile.lage.hidden = true;
  teile.lage.classList.add("d-none");
  teile.bild.removeAttribute("src");
  document.body.style.overflow = "";
}

document.addEventListener("click", function (event) {
  var ziel = event.target;
  if (!ziel) return;
  if (ziel.id === "foto-zoom-schliessen" || ziel.id === "foto-zoom") {
    schliesseFotoZoom();
    return;
  }
  var bild = ziel.closest ? ziel.closest("img.foto-zoom") : null;
  if (!bild || !bild.getAttribute("src")) return;
  event.preventDefault();
  oeffneFotoZoom(bild.currentSrc || bild.src, bild.alt);
});

document.addEventListener("keydown", function (event) {
  if (event.key === "Escape") {
    schliesseFotoZoom();
    return;
  }
  if (event.key !== "Enter" && event.key !== " ") return;
  var bild = event.target;
  if (!bild || !bild.classList || !bild.classList.contains("foto-zoom")) return;
  event.preventDefault();
  oeffneFotoZoom(bild.currentSrc || bild.src, bild.alt);
});
