// État de chargement pendant un appel à l'IA : bouton bloqué, pour éviter un double envoi.
document.querySelectorAll("form[data-attente]").forEach(function (form) {
  var bouton = form.querySelector("button");
  var contenu = bouton.innerHTML;
  form.addEventListener("submit", function () {
    bouton.disabled = true;
    bouton.innerHTML = '<span class="spinner spinner--small" aria-hidden="true"></span> ';
    bouton.append(form.dataset.attente);
    bouton.setAttribute("aria-live", "polite");
  });
  window.addEventListener("pageshow", function (e) {  // retour arrière : le bouton redevient utilisable
    if (e.persisted) { bouton.disabled = false; bouton.innerHTML = contenu; }
  });
});
