// Boksen "Læg Liv & Stiil på hjemmeskærmen". Android/Chrome får en rigtig knap; iPhone/iPad (Safari kan ikke)
// får en kort vejledning. Skjules, når siden er åbnet fra hjemmeskærmen, eller når man har trykket "Nej tak".
(function () {
  var boks = document.getElementById("hjemmeskaerm");
  if (!boks) return;
  var NOEGLE = boks.dataset.noegle || "hjemmeskaerm-nej-tak";
  var fraHjemmeskaerm = window.matchMedia("(display-mode: standalone)").matches || window.navigator.standalone === true;
  // data-altid (Min konto): vises, selv om man har sagt "Nej tak" et andet sted
  var altid = boks.dataset.altid === "1";
  var flyt = boks.dataset.flyt ? document.getElementById(boks.dataset.flyt) : null;
  function meld() {  // fortæl serveren, at genvejen er lagt ind (Min side flytter så boksen ned i bunden)
    if (!boks.dataset.meld) return;
    fetch(boks.dataset.meld, {method: "POST", credentials: "same-origin",
      body: new URLSearchParams({csrf: boks.dataset.csrf || ""})}).catch(function () {});
  }
  function tilBund() {
    flyt.appendChild(boks);
    boks.querySelectorAll("[data-hs-luk]").forEach(function (k) { k.style.display = "none"; });
  }
  if (boks.dataset.bund === "1") boks.querySelectorAll("[data-hs-luk]").forEach(function (k) { k.style.display = "none"; });
  if (fraHjemmeskaerm) { meld(); return; }
  if (!altid && localStorage.getItem(NOEGLE)) { if (!flyt) return; tilBund(); }
  var ua = navigator.userAgent;
  var ipad = /iPad/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1);
  var ios = ipad || /iPhone|iPod/.test(ua);
  var android = /Android/.test(ua);
  function vis(del) { boks.querySelector('[data-hs="' + del + '"]').hidden = false; boks.hidden = false; }
  boks.querySelectorAll("[data-hs-luk]").forEach(function (k) {
    k.addEventListener("click", function () {
      if (!altid) localStorage.setItem(NOEGLE, "1");
      if (flyt) tilBund(); else boks.hidden = true;
    });
  });
  if (ios) {
    vis("ios");
    if (ipad) { boks.querySelector('[data-hs="ipad"]').hidden = false; boks.querySelector('[data-hs="iphone"]').hidden = true; }
    return;
  }
  var udsat = null;
  window.addEventListener("beforeinstallprompt", function (e) {
    e.preventDefault(); udsat = e;
    boks.querySelector('[data-hs="android"]').hidden = true;
    vis("knap");
  });
  document.getElementById("hs-installer").addEventListener("click", function () {
    if (!udsat) return;
    udsat.prompt();
    udsat.userChoice.then(function (v) { if (v.outcome === "accepted") faerdig(); udsat = null; });
  });
  function faerdig() { meld(); if (flyt) tilBund(); else boks.hidden = true; }
  window.addEventListener("appinstalled", faerdig);
  // Android-browsere uden knap (fx Firefox): vis vejledningen, hvis knappen ikke er kommet efter 2 sekunder
  if (android) setTimeout(function () { if (!udsat) vis("android"); }, 2000);
})();
