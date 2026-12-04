(function () {
  "use strict";

  document.querySelectorAll(".dochub-assistant").forEach(initializeAssistant);

  function initializeAssistant(panel) {
    const form = panel.querySelector(".dochub-assistant__form");
    const questionInput = form.querySelector("textarea[name=question]");
    const replies = panel.querySelector(".dochub-assistant__replies");
    const loading = panel.querySelector(".dochub-assistant__loading");
    const examplesTemplate = panel.querySelector(
      ".dochub-assistant__examples-template"
    );
    const csrfToken = form.querySelector("[name=csrfmiddlewaretoken]").value;
    const stopWords = new Set(
      "a au aux avec ce ceci cela ces cet cette de des du elle elles en et eux il ils je la le les leur lui ma mais me même mes moi mon ne nos notre nous on ou où par pas pour qu que quel quelle quels quelles qui quoi sa sans se ses son sont sous sur ta te tes toi ton tu un une vos votre vous y"
        .split(" ")
    );

    function questionTerms(question) {
      return new Set(
        (question.match(/[\p{L}\p{N}]+/gu) || [])
          .map(function (word) {
            return word.toLocaleLowerCase("fr");
          })
          .filter(function (word) {
            return word.length >= 3 && !stopWords.has(word);
          })
      );
    }

    function appendHighlightedText(container, text, terms) {
      const pieces = text.match(/[\p{L}\p{N}]+|[^\p{L}\p{N}]+/gu) || [];
      pieces.forEach(function (piece) {
        if (
          /^[\p{L}\p{N}]+$/u.test(piece) &&
          terms.has(piece.toLocaleLowerCase("fr"))
        ) {
          const mark = document.createElement("mark");
          mark.textContent = piece;
          container.appendChild(mark);
        } else {
          container.appendChild(document.createTextNode(piece));
        }
      });
    }

    function addText(parent, tagName, className, text) {
      const element = document.createElement(tagName);
      if (className) element.className = className;
      element.textContent = text;
      parent.appendChild(element);
      return element;
    }

    function addAttribution(parent) {
      addText(
        parent,
        "p",
        "dochub-assistant__attribution",
        "Résultats trouvés automatiquement dans les documents"
      );
    }

    function addEmptyReply(result) {
      const reply = document.createElement("article");
      reply.className = "dochub-assistant__reply";
      addText(
        reply,
        "p",
        "dochub-assistant__empty-message",
        result.message
      );
      addText(
        reply,
        "p",
        "dochub-assistant__empty-tip",
        "Essayez avec d'autres mots-clés ou une question plus précise."
      );

      const suggestions = examplesTemplate.content.cloneNode(true);
      suggestions.querySelectorAll("button").forEach(function (button) {
        button.addEventListener("click", function () {
          questionInput.value = button.textContent.trim();
          form.requestSubmit();
        });
      });
      reply.appendChild(suggestions);
      addAttribution(reply);
      replies.appendChild(reply);
    }

    function addPassage(card, passage, terms) {
      const passageElement = document.createElement("section");
      passageElement.className = "dochub-assistant__passage";
      const passageHeading = document.createElement("div");
      passageHeading.className = "dochub-assistant__passage-heading";
      addText(
        passageHeading,
        "span",
        "dochub-assistant__page",
        passage.page ? "Page " + passage.page : "Page non précisée"
      );
      if (passage.is_best) {
        addText(
          passageHeading,
          "span",
          "dochub-assistant__best",
          "Meilleur résultat"
        );
      }
      passageElement.appendChild(passageHeading);

      const excerpt = document.createElement("p");
      excerpt.className = "dochub-assistant__excerpt";
      const truncated = passage.text.length > 250;
      const expandedText = passage.text;
      function renderExcerpt(expanded) {
        excerpt.replaceChildren();
        const shownText = expanded ? expandedText : expandedText.slice(0, 250);
        appendHighlightedText(excerpt, shownText, terms);
        if (!expanded && truncated) {
          excerpt.appendChild(document.createTextNode("…"));
        }
      }
      renderExcerpt(false);
      passageElement.appendChild(excerpt);

      if (truncated) {
        const toggle = document.createElement("button");
        toggle.type = "button";
        toggle.className = "dochub-assistant__toggle";
        toggle.textContent = "Voir plus";
        toggle.setAttribute("aria-expanded", "false");
        toggle.addEventListener("click", function () {
          const expanded = toggle.getAttribute("aria-expanded") !== "true";
          toggle.setAttribute("aria-expanded", String(expanded));
          toggle.textContent = expanded ? "Voir moins" : "Voir plus";
          renderExcerpt(expanded);
        });
        passageElement.appendChild(toggle);
      }
      card.appendChild(passageElement);
    }

    function addDocumentCard(documentResult, terms) {
      const card = document.createElement("article");
      card.className = "dochub-assistant__document card";

      const title = document.createElement("a");
      title.className = "dochub-assistant__document-title";
      title.href = documentResult.url;
      title.textContent = documentResult.title;
      card.appendChild(title);

      const metadata = document.createElement("div");
      metadata.className = "dochub-assistant__document-meta";
      addText(
        metadata,
        "span",
        "dochub-assistant__badge",
        documentResult.type_document
      );
      addText(
        metadata,
        "span",
        "dochub-assistant__badge",
        documentResult.thematique
      );

      const relevanceLabels = {
        high: "Très pertinent",
        medium: "Pertinent",
        low: "Peu pertinent",
      };
      const relevance = addText(
        metadata,
        "span",
        "dochub-assistant__relevance dochub-assistant__relevance--" +
          documentResult.relevance,
        relevanceLabels[documentResult.relevance] || "Pertinence inconnue"
      );
      relevance.title = "Score : " + Number(documentResult.best_score).toFixed(2);
      card.appendChild(metadata);

      documentResult.passages.forEach(function (passage) {
        addPassage(card, passage, terms);
      });

      const openLink = document.createElement("a");
      openLink.className = "btn secondary dochub-assistant__open";
      openLink.href = documentResult.url;
      openLink.textContent = "Ouvrir le document";
      card.appendChild(openLink);
      return card;
    }

    function addResults(result, question) {
      if (result.status === "empty") {
        addEmptyReply(result);
        return;
      }

      const reply = document.createElement("article");
      reply.className = "dochub-assistant__reply";
      addText(reply, "p", "dochub-assistant__summary", result.summary);
      const terms = questionTerms(question);
      result.documents.forEach(function (documentResult) {
        reply.appendChild(addDocumentCard(documentResult, terms));
      });
      addAttribution(reply);
      replies.appendChild(reply);
    }

    function addError(message) {
      const reply = document.createElement("article");
      reply.className = "dochub-assistant__reply";
      addText(reply, "p", "dochub-assistant__error", message);
      addAttribution(reply);
      replies.appendChild(reply);
    }

    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      const question = questionInput.value.trim();
      if (!question) {
        questionInput.focus();
        return;
      }

      loading.hidden = false;
      form.querySelector("button[type=submit]").disabled = true;
      try {
        const response = await fetch(panel.dataset.askUrl, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": csrfToken,
          },
          body: JSON.stringify({ question: question }),
        });
        const result = await response.json();
        if (!response.ok) {
          addError(result.message || "La recherche a échoué. Réessayez.");
        } else {
          addResults(result, question);
        }
      } catch (error) {
        addError("La recherche n'a pas pu aboutir. Vérifiez votre connexion.");
      } finally {
        loading.hidden = true;
        form.querySelector("button[type=submit]").disabled = false;
        questionInput.focus();
      }
    });
  }
})();
