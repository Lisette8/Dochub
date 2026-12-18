(function () {
  "use strict";

  const common = window.RagCommon;
  const searchForm = document.querySelector(".qdrant-search-form");
  if (searchForm) initializeSearch(searchForm);

  document.querySelectorAll(".qdrant-reindex-form").forEach(function (form) {
    form.addEventListener("submit", function () {
      const button = form.querySelector("button[type=submit]");
      common.setButtonBusy(
        button,
        true,
        "Réindexer tous les documents",
        "Réindexation en cours… cela peut prendre plusieurs minutes"
      );
    });
  });

  function initializeSearch(form) {
    const input = form.querySelector("[name=query]");
    const submitButton = form.querySelector("button[type=submit]");
    const csrfToken = form.querySelector("[name=csrfmiddlewaretoken]").value;
    const results = document.querySelector(".qdrant-search-results");
    const output = document.querySelector(".qdrant-search-output");
    const loading = document.querySelector(".qdrant-search-loading");
    const loadingNote = loading.querySelector(".qdrant-search-loading__note");

    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      const question = input.value.trim();
      if (!question) {
        input.focus();
        return;
      }

      const previousHeight = output.getBoundingClientRect().height;
      output.style.minHeight = Math.max(previousHeight, 82) + "px";
      common.clearChildren(results);
      loadingNote.hidden = true;
      loadingNote.textContent = "";
      loading.hidden = false;
      results.setAttribute("aria-busy", "true");
      common.setButtonBusy(submitButton, true, "Rechercher", "Recherche en cours…");

      const payload = {
        question: question,
        top_k: Number(form.querySelector("[name=top_k]").value),
        type_document: form.querySelector("[name=type_document]").value,
        thematique: form.querySelector("[name=thematique]").value,
        ignore_threshold: form.querySelector("[name=ignore_threshold]").checked,
      };

      try {
        const request = await common.requestJson(
          form.dataset.searchUrl,
          {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-CSRFToken": csrfToken,
            },
            body: JSON.stringify(payload),
          },
          function () {
            loadingNote.textContent =
              "La première recherche peut prendre quelques secondes.";
            loadingNote.hidden = false;
          }
        );
        if (!request.response.ok) {
          renderError(
            request.data.message ||
              (request.response.status === 503
                ? "Qdrant est temporairement indisponible."
                : "La recherche a échoué."),
            form
          );
        } else {
          renderResults(request.data, question, form);
        }
      } catch (error) {
        renderError(
          error.timedOut
            ? "La recherche prend trop de temps."
            : "La recherche n’a pas pu aboutir. Vérifiez votre connexion.",
          form
        );
      } finally {
        loading.hidden = true;
        results.setAttribute("aria-busy", "false");
        output.style.minHeight = "";
        common.setButtonBusy(submitButton, false, "Rechercher", "");
        input.focus();
      }
    });
  }

  function renderError(message, form) {
    const error = common.createElement("p", "qdrant-search-error", message);
    resultsContainer().appendChild(error);
    common.addRetryButton(error.parentElement, form);
  }

  function renderResults(data, question, form) {
    const container = resultsContainer();
    if (data.status === "empty" || !data.results.length) {
      container.appendChild(
        common.createElement(
          "p",
          "qdrant-search-empty",
          "Aucun passage au-dessus du seuil. Cochez « Ignorer le seuil » pour voir les scores."
        )
      );
      return;
    }

    const documentCount = new Set(
      data.results.map(function (result) {
        return result.document_id;
      })
    ).size;
    const summary = common.createElement(
      "p",
      "qdrant-search-summary",
      data.results.length +
        " passage" +
        (data.results.length === 1 ? "" : "s") +
        " · " +
        documentCount +
        " document" +
        (documentCount === 1 ? "" : "s") +
        " · " +
        data.elapsed_ms +
        " ms · seuil " +
        Number(data.threshold).toLocaleString("fr-FR", {
          minimumFractionDigits: 2,
          maximumFractionDigits: 2,
        })
    );
    container.appendChild(summary);

    if (data.detected_identifiers.length) {
      const identifiers = common.createElement(
        "div",
        "qdrant-search-identifiers"
      );
      identifiers.setAttribute("aria-label", "Identifiants détectés");
      data.detected_identifiers.forEach(function (identifier) {
        identifiers.appendChild(
          common.createElement("span", "qdrant-search-badge", identifier)
        );
      });
      container.appendChild(identifiers);
    }

    const terms = common.questionTerms(question);
    data.results.forEach(function (result) {
      container.appendChild(renderResult(result, data.threshold, terms));
    });
  }

  function renderResult(result, threshold, terms) {
    const card = common.createElement("article", "qdrant-result");
    if (result.below_threshold) card.classList.add("qdrant-result--below-threshold");

    const header = common.createElement("header", "qdrant-result__header");
    header.appendChild(
      common.createElement("span", "qdrant-result__rank", "#" + result.rank)
    );
    const title = common.createElement(
      "a",
      "qdrant-result__title",
      result.title
    );
    title.href = result.url;
    header.appendChild(title);
    header.appendChild(
      common.createElement(
        "span",
        "qdrant-result__location",
        "Page " +
          (result.page || "non précisée") +
          " · chunk " +
          result.chunk_index +
          "/" +
          result.total_chunks
      )
    );
    card.appendChild(header);

    const badges = common.createElement("div", "qdrant-result__badges");
    badges.appendChild(
      common.createElement("span", "qdrant-search-badge", result.type_document)
    );
    badges.appendChild(
      common.createElement("span", "qdrant-search-badge", result.thematique)
    );
    if (result.below_threshold) {
      badges.appendChild(
        common.createElement(
          "span",
          "qdrant-result__threshold-label",
          "Sous le seuil"
        )
      );
    }
    card.appendChild(badges);

    const scores = common.createElement("div", "qdrant-result__scores");
    scores.appendChild(
      common.createElement(
        "span",
        "",
        "Score cosinus : " + Number(result.score).toFixed(2)
      )
    );
    scores.appendChild(
      common.createElement(
        "span",
        "",
        "Classement : " + Number(result.ranking_score).toFixed(2)
      )
    );
    card.appendChild(scores);

    const score = Math.max(0, Math.min(100, Number(result.score) * 100));
    const marker = Math.max(0, Math.min(100, Number(threshold) * 100));
    const meter = common.createElement("div", "qdrant-score-meter");
    meter.style.setProperty("--score", score + "%");
    meter.style.setProperty("--threshold", marker + "%");
    meter.setAttribute(
      "role",
      "img"
    );
    meter.setAttribute(
      "aria-label",
      "Score cosinus " +
        Number(result.score).toFixed(2) +
        " ; seuil " +
        Number(threshold).toFixed(2)
    );
    meter.appendChild(common.createElement("span", "qdrant-score-meter__fill"));
    meter.appendChild(
      common.createElement("span", "qdrant-score-meter__threshold")
    );
    card.appendChild(meter);

    const text = common.createElement("div", "qdrant-result__text");
    common.appendExpandableText(text, result.text, terms, 250);
    card.appendChild(text);
    return card;
  }

  function resultsContainer() {
    return document.querySelector(".qdrant-search-results");
  }
})();
