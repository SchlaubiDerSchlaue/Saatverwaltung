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
