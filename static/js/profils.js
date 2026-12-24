(function () {
  function numeroter(formset) {
    var n = 0;
    formset.querySelectorAll("[data-lignes] > [data-ligne]").forEach(function (ligne) {
      if (ligne.hidden) { return; }
      n += 1;
      var numero = ligne.querySelector("[data-numero]");
      if (numero) { numero.textContent = String(n).padStart(2, "0"); }
    });
  }

  function retirer(ligne, formset) {
    var case_ = ligne.querySelector(".pf-supprimer input[type=checkbox]");
    if (case_) { case_.checked = true; }
    ligne.hidden = true;
    numeroter(formset);
  }

  document.querySelectorAll("[data-formset]").forEach(function (formset) {
    var prefixe = formset.getAttribute("data-formset");
    var total = formset.querySelector("input[name='" + prefixe + "-TOTAL_FORMS']");
    var maximum = formset.querySelector("input[name='" + prefixe + "-MAX_NUM_FORMS']");
    var lignes = formset.querySelector("[data-lignes]");
    var modele = formset.querySelector("template[data-modele]");
    var ajouter = formset.querySelector("[data-ajouter]");

    lignes.querySelectorAll("[data-ligne]").forEach(function (ligne) {
      var case_ = ligne.querySelector(".pf-supprimer input[type=checkbox]");
      if (case_ && case_.checked) { ligne.hidden = true; }
    });
    numeroter(formset);

    formset.addEventListener("click", function (e) {
      var bouton = e.target.closest("[data-retirer]");
      if (bouton) { retirer(bouton.closest("[data-ligne]"), formset); }
    });

    ajouter.addEventListener("click", function () {
      var index = parseInt(total.value, 10) || 0;
      if (maximum && index >= parseInt(maximum.value, 10)) { return; }
      var html = modele.innerHTML.replace(/__prefix__/g, String(index));
      var conteneur = document.createElement("div");
      conteneur.innerHTML = html.trim();
      var ligne = conteneur.firstElementChild;
      lignes.appendChild(ligne);
      total.value = index + 1;
      numeroter(formset);
      initialiserEtiquettes(ligne);
      initialiserPeriodes(ligne);
      var premier = ligne.querySelector("input:not([type=hidden]):not([type=checkbox]), textarea, select");
      if (premier) { premier.focus(); }
    });
  });

  function initialiserPeriodes(racine) {
    racine.querySelectorAll(".pf-periode").forEach(function (periode) {
      var case_ = periode.querySelector(".pf-en-cours input[type=checkbox]");
      var fin = periode.querySelectorAll("input[type=number]")[1];
      if (!case_ || !fin) { return; }
      var maj = function () { fin.disabled = case_.checked; if (case_.checked) { fin.value = ""; } };
      case_.addEventListener("change", maj);
      maj();
    });
  }

  var compteur = 0;
  function initialiserEtiquettes(racine) {
    racine.querySelectorAll("textarea[data-tags]").forEach(function (zone) {
      if (zone.dataset.pret || zone.closest("template")) { return; }
      zone.dataset.pret = "1";
      var boite = document.createElement("div");
      boite.className = "pf-tags";
      var saisie = document.createElement("input");
      saisie.type = "text";
      saisie.className = "pf-tags-saisie";
      saisie.setAttribute("aria-label", zone.labels && zone.labels[0] ? zone.labels[0].textContent : "Ajouter");
      saisie.placeholder = "Ajouter…";
      var suggestions = (zone.getAttribute("data-suggestions") || "").split("|").filter(Boolean);
      if (suggestions.length) {
        compteur += 1;
        var liste = document.createElement("datalist");
        liste.id = "pf-suggestions-" + compteur;
        suggestions.forEach(function (s) { var o = document.createElement("option"); o.value = s; liste.appendChild(o); });
        boite.appendChild(liste);
        saisie.setAttribute("list", liste.id);
      }
      var valeurs = function () {
        return zone.value.split(/[\n;,]+/).map(function (v) { return v.trim(); }).filter(Boolean);
      };
      var ecrire = function (liste_) { zone.value = liste_.join("\n"); dessiner(); };
      var ajouter = function (texte) {
        var morceaux = texte.split(/[\n;,]+/).map(function (v) { return v.trim(); }).filter(Boolean);
        if (!morceaux.length) { return; }
        var actuelles = valeurs();
        var minuscules = actuelles.map(function (v) { return v.toLowerCase(); });
        morceaux.forEach(function (m) {
          if (minuscules.indexOf(m.toLowerCase()) === -1) { actuelles.push(m); minuscules.push(m.toLowerCase()); }
        });
        ecrire(actuelles);
      };
      var dessiner = function () {
        boite.querySelectorAll(".pf-tag").forEach(function (t) { t.remove(); });
        valeurs().forEach(function (v, i) {
          var puce = document.createElement("span");
          puce.className = "pf-tag";
          puce.textContent = v;
          var x = document.createElement("button");
          x.type = "button";
          x.className = "pf-tag-x";
          x.setAttribute("aria-label", "Retirer " + v);
          x.textContent = "×";
          x.addEventListener("click", function () {
            var liste_ = valeurs();
            liste_.splice(i, 1);
            ecrire(liste_);
            saisie.focus();
          });
          puce.appendChild(x);
          boite.insertBefore(puce, saisie);
        });
      };
      saisie.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === "," || e.key === ";") {
          e.preventDefault();
          ajouter(saisie.value);
          saisie.value = "";
        } else if (e.key === "Backspace" && !saisie.value) {
          var liste_ = valeurs();
          if (liste_.length) { liste_.pop(); ecrire(liste_); }
        }
      });
      saisie.addEventListener("change", function () {
        if (suggestions.indexOf(saisie.value) !== -1) { ajouter(saisie.value); saisie.value = ""; }
      });
      saisie.addEventListener("blur", function () {
        if (saisie.value.trim()) { ajouter(saisie.value); saisie.value = ""; }
      });
      saisie.addEventListener("paste", function (e) {
        var texte = (e.clipboardData || window.clipboardData).getData("text");
        if (/[\n;,]/.test(texte)) { e.preventDefault(); ajouter(texte); }
      });
      boite.addEventListener("click", function (e) { if (e.target === boite) { saisie.focus(); } });
      boite.appendChild(saisie);
      zone.hidden = true;
      zone.parentNode.insertBefore(boite, zone.nextSibling);
      if (zone.id) { saisie.id = zone.id + "-saisie"; var l = zone.labels && zone.labels[0]; if (l) { l.htmlFor = saisie.id; } }
      dessiner();
    });
  }

  initialiserEtiquettes(document);
  initialiserPeriodes(document);

  var formulaire = document.getElementById("pf-form");
  if (formulaire) {
    formulaire.addEventListener("submit", function () {
      formulaire.querySelectorAll(".pf-tags-saisie").forEach(function (s) { s.dispatchEvent(new Event("blur")); });
      formulaire.querySelectorAll(".pf-periode input:disabled").forEach(function (i) { i.disabled = false; });
    });
    var premiereErreur = formulaire.querySelector(".has-error");
    if (premiereErreur) {
      var ligne = premiereErreur.closest("[data-ligne]");
      if (ligne) { ligne.hidden = false; }
      premiereErreur.scrollIntoView({ block: "center" });
    }
    var liens = document.querySelectorAll("[data-sommaire]");
    if ("IntersectionObserver" in window && liens.length) {
      var observateur = new IntersectionObserver(function (entrees) {
        entrees.forEach(function (entree) {
          if (!entree.isIntersecting) { return; }
          liens.forEach(function (l) { l.classList.toggle("actif", l.getAttribute("data-sommaire") === entree.target.id); });
        });
      }, { rootMargin: "-30% 0px -60% 0px" });
      document.querySelectorAll(".pf-section").forEach(function (s) { observateur.observe(s); });
    }
  }

  var depot = document.querySelector("[data-depot]");
  if (depot) {
    var champ = depot.querySelector("input[type=file]");
    var nom = depot.querySelector("[data-depot-nom]");
    var afficher = function () { if (champ.files && champ.files[0]) { nom.textContent = champ.files[0].name; depot.classList.add("choisi"); } };
    champ.addEventListener("change", afficher);
    ["dragenter", "dragover"].forEach(function (t) {
      depot.addEventListener(t, function (e) { e.preventDefault(); depot.classList.add("survol"); });
    });
    ["dragleave", "drop"].forEach(function (t) {
      depot.addEventListener(t, function (e) { e.preventDefault(); depot.classList.remove("survol"); });
    });
    depot.addEventListener("drop", function (e) {
      if (e.dataTransfer && e.dataTransfer.files.length) { champ.files = e.dataTransfer.files; afficher(); }
    });
    var envoi = document.getElementById("pf-import");
    envoi.addEventListener("submit", function () {
      if (!champ.files || !champ.files.length) { return; }
      envoi.querySelector("[data-analyse]").hidden = false;
      envoi.querySelector("[data-analyser]").disabled = true;
    });
  }
})();
