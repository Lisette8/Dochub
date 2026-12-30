(function () {
  var racine = document.documentElement;
  if (!racine.classList.contains("ih-anime")) { return; }
  var auth = document.querySelector(".auth");
  var hero = document.querySelector(".auth-hero");
  if (!auth || !hero) { return; }

  var svg = hero.querySelector(".auth-hero-oeil svg");
  var regard = svg ? svg.querySelector(".lg-regard") : null;

  if (regard && window.matchMedia("(hover: hover)").matches) {
    var px = 0, py = 0, prevu = false;
    var suivre = function () {
      prevu = false;
      var r = svg.getBoundingClientRect();
      var dx = px - (r.left + r.width / 2);
      var dy = py - (r.top + r.height / 2);
      var d = Math.sqrt(dx * dx + dy * dy) || 1;
      var f = Math.min(1, d / 420);
      regard.style.setProperty("--ih-rx", (dx / d * f * 10).toFixed(2) + "px");
      regard.style.setProperty("--ih-ry", (dy / d * f * 2).toFixed(2) + "px");
    };
    document.addEventListener("pointermove", function (e) {
      px = e.clientX;
      py = e.clientY;
      auth.classList.remove("ih-lit");
      if (!prevu) { prevu = true; window.requestAnimationFrame(suivre); }
    });
    racine.addEventListener("mouseleave", function () {
      regard.style.setProperty("--ih-rx", "0px");
      regard.style.setProperty("--ih-ry", "0px");
    });
  }

  auth.addEventListener("focusin", function (e) {
    var champ = e.target;
    if (!champ.matches || !champ.matches(".auth-form input, .auth-form select, .auth-form textarea")) { return; }
    var secret = champ.type === "password";
    auth.classList.toggle("ih-secret", secret);
    auth.classList.toggle("ih-lit", !secret && champ.type !== "checkbox" && champ.type !== "hidden");
  });
  auth.addEventListener("focusout", function (e) {
    if (e.relatedTarget && auth.contains(e.relatedTarget) && e.relatedTarget.matches(".auth-form input, .auth-form select, .auth-form textarea")) { return; }
    auth.classList.remove("ih-secret", "ih-lit");
  });

  var connexion = new URL(hero.getAttribute("data-connexion") || "/", window.location.href).pathname;
  var enCours = false;
  auth.addEventListener("click", function (e) {
    var lien = e.target.closest ? e.target.closest(".auth-form a[href]") : null;
    if (!lien || enCours || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) { return; }
    if (lien.target && lien.target !== "_self") { return; }
    var url = new URL(lien.href, window.location.href);
    if (url.origin !== window.location.origin || url.pathname === window.location.pathname) { return; }
    var sens = url.pathname === connexion ? "arriere" : "avant";
    e.preventDefault();
    enCours = true;
    try { window.sessionStorage.setItem("ih-auth-sens", sens); } catch (x) {}
    auth.classList.remove("ih-secret", "ih-lit");
    auth.classList.add("auth--sortie-" + sens);
    window.setTimeout(function () { window.location.href = url.href; }, 320);
  });
})();