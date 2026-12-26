(function () {
  "use strict";

  // Removes the "Traitement en cours" marks once the server has finished.
  const url = document.currentScript.dataset.url;

  async function check() {
    try {
      const response = await fetch(url);
      if (!response.ok) return;
      const pending = new Set((await response.json()).ids.map(String));
      document.querySelectorAll("[data-traitement]").forEach(function (mark) {
        if (pending.has(mark.dataset.traitement)) return;
        if ("recharger" in mark.dataset) window.location.reload();
        mark.remove();
      });
    } catch (error) {
      // The server may be restarting: try again at the next check.
    }
    if (document.querySelector("[data-traitement]")) setTimeout(check, 2000);
  }

  setTimeout(check, 1500);
})();
