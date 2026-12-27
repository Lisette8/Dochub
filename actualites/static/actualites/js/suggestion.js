(function () {
  var bouton = document.getElementById("btn-suggerer");
  if (!bouton) return;
  var form = bouton.closest("form");
  var message = document.getElementById("suggestion-message");
  var zone = document.getElementById("suggestion-resultat");
  var motsZone = document.getElementById("suggestion-mots");
  var catZone = document.getElementById("suggestion-categorie");
  var champMots = document.getElementById("id_mots_cles");
  var champCat = document.getElementById("id_categorie");

  function afficher(texte) {
    message.textContent = texte;
    message.hidden = !texte;
  }

  function ajouterMot(mot) {
    var actuels = champMots.value.split(",").map(function (m) { return m.trim(); }).filter(Boolean);
    if (actuels.some(function (m) { return m.toLowerCase() === mot.toLowerCase(); })) return;
    actuels.push(mot);
    var texte = actuels.join(", ");
    if (texte.length <= 200) champMots.value = texte;
    else afficher("Limite de 200 caractères atteinte pour les mots-clés.");
  }

  bouton.addEventListener("click", function () {
    var donnees = new FormData();
    donnees.append("titre", document.getElementById("id_titre").value);
    donnees.append("description", document.getElementById("id_description").value);
    donnees.append("csrfmiddlewaretoken", form.querySelector("[name=csrfmiddlewaretoken]").value);
    bouton.disabled = true;
    zone.hidden = true;
    afficher("Analyse en cours…");
    fetch(bouton.dataset.url, { method: "POST", body: donnees, credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error("http"); return r.json(); })
      .then(function (d) {
        motsZone.textContent = "";
        catZone.textContent = "";
        if (!d.disponible) {
          afficher("La suggestion automatique est indisponible : saisissez les mots-clés à la main.");
          return;
        }
        if (d.message) { afficher(d.message); return; }
        afficher((d.source === "llm" ? "Suggestions générées par le modèle de langage" : "Suggestions générées par le modèle local") + " : cliquez pour les ajouter.");
        d.mots_cles.forEach(function (mot) {
          var b = document.createElement("button");
          b.type = "button";
          b.className = "badge";
          b.textContent = "+ " + mot;
          b.addEventListener("click", function () { ajouterMot(mot); });
          motsZone.appendChild(b);
        });
        if (d.categorie) {
          var c = document.createElement("button");
          c.type = "button";
          c.className = "btn secondary";
          c.textContent = "Catégorie suggérée : " + d.categorie.libelle;
          c.addEventListener("click", function () { champCat.value = d.categorie.code; });
          catZone.appendChild(c);
        }
        zone.hidden = false;
      })
      .catch(function () {
        afficher("La suggestion automatique est indisponible : saisissez les mots-clés à la main.");
      })
      .finally(function () { bouton.disabled = false; });
  });
})();