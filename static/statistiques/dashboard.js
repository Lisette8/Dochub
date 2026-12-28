
(function () {
  "use strict";
  if (typeof Chart === "undefined") { return; }
  var data = JSON.parse(document.getElementById("stats-data").textContent);

  var THEME = {
    nuit: "#121735", indigo: "#2338A8", lavande: "#6F7FD8", brume: "#C4CBEE",
    texte: "#3A342B", muet: "#6E6559", grille: "#ECE5D6", axe: "#DDD3C1", tendance: "#9A9081",
    series: {
      "Connexions": "#2338A8",
      "Lectures d'actualités": "#B9781A",
      "Téléchargements": "#1F7A78",
      "Tickets créés": "#2338A8",
      "Dont traités à ce jour": "#2F6B3A"
    },
    unites: {
      "Connexions": ["connexion", "connexions"],
      "Lectures d'actualités": ["lecture d'actualité", "lectures d'actualités"],
      "Téléchargements": ["téléchargement", "téléchargements"],
      "Tickets créés": ["ticket créé", "tickets créés"],
      "Dont traités à ce jour": ["traité à ce jour", "traités à ce jour"]
    }
  };

  Chart.defaults.font.family = "Inter, system-ui, sans-serif";
  Chart.defaults.borderColor = "#E5DED0";
  Chart.defaults.font.size = 13;
  Chart.defaults.color = THEME.muet;
  Chart.defaults.maintainAspectRatio = false;
  Chart.defaults.plugins.legend.display = false;
  Object.assign(Chart.defaults.plugins.tooltip, {
    backgroundColor: "#FBF8F1", titleColor: THEME.nuit, bodyColor: THEME.texte, footerColor: THEME.muet,
    borderColor: THEME.axe, borderWidth: 1, padding: 12, cornerRadius: 10, boxPadding: 5,
    usePointStyle: true, titleFont: { weight: "600" }, footerFont: { weight: "400", style: "italic" }
  });

  function alpha(hex, a) {
    var n = parseInt(hex.slice(1), 16);
    return "rgba(" + (n >> 16) + "," + ((n >> 8) & 255) + "," + (n & 255) + "," + a + ")";
  }
  function somme(t) { return t.reduce(function (a, b) { return a + (b || 0); }, 0); }
  function nombre(n, unite) { return n + " " + (Math.abs(n) <= 1 ? unite[0] : unite[1]); }

  function siVide(canvas, valeurs) {
    if (somme(valeurs) > 0) { return false; }
    canvas.parentNode.insertAdjacentHTML("beforeend", '<p class="stats-canvas-vide">Aucune donnée sur cette période</p>');
    return true;
  }

  function infobulle(notes) {
    return {
      filter: function (item) { return item.raw !== null; },
      callbacks: {
        title: function (items) { return items.length ? data.titres[items[0].dataIndex] : ""; },
        label: function (ctx) {
          var u = THEME.unites[ctx.dataset.label];
          if (!u) { return " " + ctx.dataset.label + " : " + String(ctx.raw).replace(".", ","); }
          return " " + nombre(ctx.raw, u);
        },
        footer: function (items) { return items.length ? (notes[items[0].dataIndex] || "") : ""; }
      }
    };
  }

  function etiquetteX(valeur, i) {
    var n = data.labels.length;
    var largeur = Math.max.apply(null, data.labels.map(function (l) { return l.length; })) * 7 + 30;
    var pas = Math.max(1, Math.ceil(n / Math.max(2, Math.floor((this.chart.chartArea ? this.chart.chartArea.width : this.chart.width) / largeur))));
    var partiels = (this.chart.options.plugins.zonesPartielles || {}).indices || [];
    var texte = data.labels[i] + (partiels.indexOf(i) >= 0 ? " *" : "");
    if (i === 0 || i === n - 1) { return texte; }
    return (i % pas === 0 && n - 1 - i >= pas) ? texte : "";
  }

  var zonesPartielles = {
    id: "zonesPartielles",
    beforeDraw: function (chart) {
      chart.ctx.save();
      chart.ctx.fillStyle = "#FBF8F1";
      chart.ctx.fillRect(0, 0, chart.width, chart.height);
      chart.ctx.restore();
    },
    beforeDatasetsDraw: function (chart, args, opts) {
      var x = chart.scales.x, zone = chart.chartArea, n = chart.data.labels.length;
      if (!opts.indices || !x || !n) { return; }
      var demi = n > 1 ? Math.abs(x.getPixelForValue(1) - x.getPixelForValue(0)) / 2 : zone.width / 2;
      var ctx = chart.ctx;
      ctx.save();
      ctx.fillStyle = "rgba(217, 195, 160, 0.24)";
      opts.indices.forEach(function (i) {
        var cx = x.getPixelForValue(i);
        var g = Math.max(zone.left, cx - demi), d = Math.min(zone.right, cx + demi);
        ctx.fillRect(g, zone.top, d - g, zone.bottom - zone.top);
      });
      ctx.restore();
    }
  };
  Chart.register(zonesPartielles);
  function indices(partiels) {
    return partiels.reduce(function (t, p, i) { if (p) { t.push(i); } return t; }, []);
  }

  function axes(titreY, options) {
    options = options || {};
    return {
      x: { grid: { display: false }, border: { color: THEME.axe },
           ticks: { maxRotation: 0, autoSkip: false, color: THEME.texte, callback: etiquetteX } },
      y: { beginAtZero: true, min: 0, grid: { color: THEME.grille }, border: { display: false },
           title: { display: !!titreY, text: titreY, color: THEME.texte, font: { size: 12 } },
           ticks: { precision: 0, maxTicksLimit: options.ticks || 5, color: THEME.texte } }
    };
  }

  function activite() {
    var canvas = document.getElementById("chart-activite");
    if (!canvas) { return; }
    var groupe = data.series.activite;
    siVide(canvas, [].concat.apply([], groupe.map(function (s) { return s[1]; })));
    var partiels = data.partiels_activite;
    var notes = data.notes_activite;

    if (data.granularite === "mois") {
      new Chart(canvas, {
        type: "bar",
        data: { labels: data.labels, datasets: groupe.map(function (s) {
          var c = THEME.series[s[0]];
          return { label: s[0], data: s[1], backgroundColor: c, borderRadius: 5,
                   borderSkipped: "start", maxBarThickness: 26, categoryPercentage: 0.7, barPercentage: 0.9 };
        }) },
        options: { interaction: { mode: "index", intersect: false },
                   plugins: { tooltip: infobulle(notes), zonesPartielles: { indices: indices(partiels) } },
                   scales: axes("Nombre d'actions", { ticks: 6 }) }
      });
      return;
    }

    var datasets = groupe.map(function (s, i) {
      var c = THEME.series[s[0]];
      return {
        label: s[0], data: s[1], borderColor: c, pointBackgroundColor: c,
        borderWidth: 3,
        pointRadius: data.labels.length <= 16 ? 3 : 0, pointBorderColor: "#FBF8F1", pointBorderWidth: 1.5,
        pointHoverRadius: 5, pointHoverBorderWidth: 2, pointHoverBorderColor: "#FBF8F1", spanGaps: false,
        fill: i === 0 ? "origin" : false, order: i,
        backgroundColor: i === 0 ? function (ctx) {
          var a = ctx.chart.chartArea;
          if (!a) { return alpha(c, 0.08); }
          var g = ctx.chart.ctx.createLinearGradient(0, a.top, 0, a.bottom);
          g.addColorStop(0, alpha(c, 0.10));
          g.addColorStop(1, alpha(c, 0));
          return g;
        } : c
      };
    });
    if (data.moyenne_mobile) {
      datasets.push({
        label: "Moyenne des connexions sur 7 jours", data: data.moyenne_mobile, borderColor: THEME.tendance,
        backgroundColor: THEME.tendance, borderWidth: 1.5,
        pointRadius: 0, pointHoverRadius: 0, fill: false, order: 9
      });
    }
    new Chart(canvas, {
      type: "line",
      data: { labels: data.labels, datasets: datasets },
      options: {
        interaction: { mode: "index", intersect: false },
        plugins: { tooltip: infobulle(notes), zonesPartielles: { indices: indices(partiels) } },
        scales: axes("Nombre d'actions", { ticks: 6 })
      }
    });
  }

  function tickets() {
    var canvas = document.getElementById("chart-tickets");
    if (!canvas) { return; }
    var groupe = data.series.tickets;
    siVide(canvas, [].concat.apply([], groupe.map(function (s) { return s[1]; })));
    new Chart(canvas, {
      type: "bar",
      data: {
        labels: data.labels,
        datasets: groupe.map(function (s) {
          return {
            label: s[0], data: s[1], borderRadius: 6, borderSkipped: "start", maxBarThickness: 22,
            categoryPercentage: 0.62, barPercentage: 0.88,
            backgroundColor: THEME.series[s[0]]
          };
        })
      },
      options: {
        interaction: { mode: "index", intersect: false },
        plugins: { tooltip: infobulle(data.notes), zonesPartielles: { indices: indices(data.partiels) } },
        scales: axes("Nombre de tickets")
      }
    });
  }

  function publications() {
    document.querySelectorAll(".stats-mini-chart").forEach(function (canvas) {
      var p = data.publications[+canvas.dataset.index];
      var valeurs = data.series.publications[+canvas.dataset.index][1];
      new Chart(canvas, {
        type: "bar",
        data: {
          labels: data.labels,
          datasets: [{
            label: p.nom, data: valeurs, borderRadius: 3, borderSkipped: "start", maxBarThickness: 14,
            backgroundColor: p.couleur
          }]
        },
        options: {
          plugins: { zonesPartielles: { indices: indices(data.partiels) }, tooltip: {
            callbacks: {
              title: function (items) { return items.length ? data.titres[items[0].dataIndex] : ""; },
              label: function (ctx) { return " " + nombre(ctx.raw, p.unite); },
              footer: function (items) { return items.length ? (data.notes[items[0].dataIndex] || "") : ""; }
            }
          } },
          scales: { x: { display: false }, y: { display: false, beginAtZero: true, suggestedMax: 1 } }
        }
      });
    });
  }

  activite();
  tickets();
  publications();

  function redimensionner() { Object.values(Chart.instances).forEach(function (c) { c.resize(); }); }
  window.addEventListener("beforeprint", redimensionner);
  window.addEventListener("afterprint", redimensionner);
  if (window.matchMedia) { window.matchMedia("print").addEventListener("change", redimensionner); }
})();
