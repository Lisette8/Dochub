(function () {
  var pile = document.getElementById("ih-toasts");
  if (!pile) return;
  document.body.appendChild(pile);

  function fermer(toast) {
    if (toast.classList.contains("sortie")) return;
    toast.classList.add("sortie");
    setTimeout(function () {
      toast.remove();
      if (!pile.children.length) pile.remove();
    }, 320);
  }

  Array.prototype.forEach.call(pile.querySelectorAll(".ih-toast"), function (toast, rang) {
    var texte = toast.querySelector("p").textContent.length;
    var duree = Math.min(12000, Math.max(6000, 3500 + texte * 55));
    if (toast.classList.contains("error")) duree += 3000;
    var reste = duree;
    var debut = 0;
    var minuteur = null;

    function lancer() {
      debut = Date.now();
      minuteur = setTimeout(function () { fermer(toast); }, reste);
      toast.classList.remove("pause");
    }

    function suspendre() {
      if (!minuteur) return;
      clearTimeout(minuteur);
      minuteur = null;
      reste -= Date.now() - debut;
      toast.classList.add("pause");
    }

    toast.style.setProperty("--ih-duree", duree + "ms");
    toast.style.setProperty("--ih-rang", rang);
    toast.querySelector(".ih-toast-fermer").addEventListener("click", function () { fermer(toast); });
    toast.addEventListener("mouseenter", suspendre);
    toast.addEventListener("mouseleave", function () { if (!toast.contains(document.activeElement)) lancer(); });
    toast.addEventListener("focusin", suspendre);
    toast.addEventListener("focusout", function (e) { if (!toast.contains(e.relatedTarget) && !toast.matches(":hover")) lancer(); });
    toast.addEventListener("keydown", function (e) { if (e.key === "Escape") fermer(toast); });
    lancer();
  });
})();
