(function () {
  var menu = document.getElementById("notif-menu");
  if (!menu) { return; }
  var liste = menu.querySelector("[data-notif-liste]");
  var compte = menu.querySelector("[data-notif-compte]");
  var resume = menu.querySelector("summary");
  var marquees = false;

  function jeton() {
    var champ = menu.querySelector("input[name=csrfmiddlewaretoken]");
    if (champ) { return champ.value; }
    var morceau = document.cookie.split("; ").filter(function (c) { return c.indexOf("csrftoken=") === 0; })[0];
    return morceau ? decodeURIComponent(morceau.split("=")[1]) : "";
  }

  function envoyer(url, donnees) {
    return fetch(url, {
      method: "POST",
      body: donnees || new FormData(),
      headers: { "X-CSRFToken": jeton(), "X-Requested-With": "fetch" },
      credentials: "same-origin"
    }).then(function (r) { if (!r.ok) { throw new Error(r.status); } return r.json(); });
  }

  function retirerBadge() {
    var badge = menu.querySelector(".notif-badge");
    if (badge) { badge.remove(); }
    resume.setAttribute("aria-label", "Notifications");
  }

  function afficherVide() {
    if (!liste.querySelector(".notif-item")) {
      var vide = document.createElement("li");
      vide.className = "notif-vide";
      vide.textContent = "Aucune notification.";
      liste.appendChild(vide);
    }
  }

  menu.addEventListener("toggle", function () {
    if (menu.open && !marquees && menu.querySelector(".notif-badge")) {
      marquees = true;
      envoyer(menu.dataset.luesUrl).then(retirerBadge).catch(function () { marquees = false; });
    }
    if (!menu.open) {
      liste.querySelectorAll(".notif-item.nouvelle").forEach(function (li) { li.classList.remove("nouvelle"); });
    }
  });

  liste.addEventListener("submit", function (e) {
    var form = e.target.closest("[data-notif-supprimer]");
    if (!form) { return; }
    e.preventDefault();
    var item = form.closest(".notif-item");
    item.classList.add("sortie");
    envoyer(form.action, new FormData(form)).then(function (reponse) {
      item.remove();
      if (compte) { compte.textContent = reponse.total; }
      if (!reponse.non_lues) { retirerBadge(); }
      afficherVide();
    }).catch(function () { form.submit(); });
  });

  document.addEventListener("click", function (e) { if (menu.open && !menu.contains(e.target)) { menu.open = false; } });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && menu.open) { menu.open = false; resume.focus(); } });
})();
