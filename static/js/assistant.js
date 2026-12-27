(function () {
  "use strict";

  document.querySelectorAll(".dochub-assistant").forEach(initializeAssistant);

  function initializeAssistant(panel) {
    const common = window.RagCommon;
    const form = panel.querySelector(".dochub-assistant__form");
    const questionInput = form.querySelector("textarea[name=question]");
    const replies = panel.querySelector(".dochub-assistant__replies");
    const loading = panel.querySelector(".dochub-assistant__loading");
    const loadingNote = panel.querySelector(".dochub-assistant__loading-note");
    const submitButton = form.querySelector("button[type=submit]");
    const examplesTemplate = panel.querySelector(
      ".dochub-assistant__examples-template"
    );
    const resetButton = panel.querySelector(".dochub-assistant__reset");
    const csrfToken = form.querySelector("[name=csrfmiddlewaretoken]").value;
    // Last exchanges, sent with each question so that follow-ups are understood.
    const historyLimit = 3;
    let history = [];
    let failedElements = [];

    function addText(parent, tagName, className, text) {
      const element = common.createElement(tagName, className, text);
      parent.appendChild(element);
      return element;
    }

    function addAttribution(parent, generated) {
      addText(
        parent,
        "p",
        "dochub-assistant__attribution",
        generated
          ? "Réponse générée automatiquement par IA"
          : "Résultats trouvés automatiquement dans les documents"
      );
    }

    function addExamples(reply) {
      const suggestions = examplesTemplate.content.cloneNode(true);
      suggestions.querySelectorAll("button").forEach(function (button) {
        button.addEventListener("click", function () {
          questionInput.value = button.textContent.trim();
          form.requestSubmit();
        });
      });
      reply.appendChild(suggestions);
    }

    function addEmptyReply(result) {
      const reply = document.createElement("article");
      reply.className = "dochub-assistant__reply";
      addText(
        reply,
        "p",
        "dochub-assistant__empty-message",
        result.message || "Aucun contenu pertinent trouvé dans les documents."
      );
      addText(
        reply,
        "p",
        "dochub-assistant__empty-tip",
        "Essayez avec d'autres mots-clés ou une question plus précise."
      );
      addExamples(reply);
      addAttribution(reply);
      replies.appendChild(reply);
    }

    function addSource(parent, passage) {
      const source = document.createElement("p");
      source.className = "dochub-assistant__source";
      const pageValue = Array.isArray(passage.page)
        ? passage.page.join(", ")
        : passage.page;
      const page = pageValue ? "page " + pageValue : "page non précisée";
      const section = passage.section
        ? ", section " + passage.section
        : "";
      const number = passage.number ? "[" + passage.number + "] " : "Source : ";
      addText(
        source,
        "span",
        "",
        number + passage.title + ", " + page + section + " "
      );
      const link = document.createElement("a");
      link.href = passage.link || passage.url;
      link.textContent = "Ouvrir le document";
      source.appendChild(link);
      parent.appendChild(source);
    }

    function addFeaturedPassage(parent, passage, terms) {
      const content = document.createElement("div");
      content.className = "dochub-assistant__featured";
      const excerpt = document.createElement("p");
      excerpt.className = "dochub-assistant__excerpt";
      common.appendHighlightedText(excerpt, passage.text, terms);
      content.appendChild(excerpt);
      addSource(content, passage);
      parent.appendChild(content);
    }

    function passageKey(documentResult, passage) {
      return passage.passage_id || [
        documentResult ? documentResult.document_id : passage.document_id,
        passage.page,
        passage.text,
      ].join("|");
    }

    function featuredKey(passage) {
      return passage.passage_id || [
        passage.document_id,
        passage.page,
        passage.text,
      ].join("|");
    }

    function addOtherPassages(reply, documents, sections, featuredKeys, terms) {
      const otherPassages = [];
      const otherKeys = new Set();
      function addOther(documentResult, passage) {
        const key = passageKey(documentResult, passage);
        if (!featuredKeys.has(key) && !otherKeys.has(key)) {
          otherKeys.add(key);
          otherPassages.push({
            documentResult: documentResult,
            passage: passage,
          });
        }
      }
      documents.forEach(function (documentResult) {
        documentResult.passages.forEach(function (passage) {
          addOther(documentResult, passage);
        });
      });
      (sections || []).forEach(function (section) {
        section.passages.slice(1).forEach(function (passage) {
          addOther(null, passage);
        });
      });
      if (!otherPassages.length) return;

      const details = document.createElement("details");
      details.className = "dochub-assistant__others";
      addText(
        details,
        "summary",
        "",
        "Voir les autres passages trouvés (" + otherPassages.length + ")"
      );
      otherPassages.forEach(function (item) {
        const passageBlock = document.createElement("article");
        passageBlock.className = "dochub-assistant__other-passage";
        const title = item.documentResult
          ? item.documentResult.title
          : item.passage.title;
        addText(
          passageBlock,
          "h3",
          "dochub-assistant__other-title",
          title
        );
        const excerpt = document.createElement("p");
        excerpt.className = "dochub-assistant__excerpt";
        common.appendHighlightedText(excerpt, item.passage.text, terms);
        passageBlock.appendChild(excerpt);
        addSource(
          passageBlock,
          Object.assign({}, item.passage, {
            title: title,
            url: item.documentResult
              ? item.documentResult.url
              : item.passage.url,
          })
        );
        details.appendChild(passageBlock);
      });
      reply.appendChild(details);
    }

    function addResults(result, question) {
      if (result.status === "empty") {
        addEmptyReply(result);
        return;
      }

      const reply = document.createElement("article");
      reply.className = "dochub-assistant__reply";
      addText(reply, "p", "dochub-assistant__summary", result.summary);
      if (result.warning) {
        addText(reply, "p", "dochub-assistant__warning", result.warning);
      }
      const terms = common.questionTerms(question);
      const featuredKeys = new Set();

      if (result.generated && typeof result.answer === "string") {
        const block = document.createElement("section");
        block.className = "dochub-assistant__answer-section";
        addText(block, "h2", "dochub-assistant__answer-title", "Réponse");
        addText(
          block,
          "p",
          "dochub-assistant__generated-answer",
          result.answer
        );
        const sources = result.sources || [];
        if (sources.length) {
          const list = document.createElement("div");
          sources.forEach(function (source) {
            addSource(list, source);
          });
          const count = " les sources (" + sources.length + ")";
          makeCollapsible(list, false, "Réduire" + count, "Afficher" + count);
          block.appendChild(list);
        }
        reply.appendChild(block);
      } else if (result.sections && result.sections.length) {
        result.sections.forEach(function (section) {
          const block = document.createElement("section");
          block.className = "dochub-assistant__answer-section";
          addText(block, "h2", "dochub-assistant__answer-title", section.label);
          if (!section.passages.length) {
            addText(
              block,
              "p",
              "dochub-assistant__empty-message",
              "Rien trouvé pour le " + section.label + " dans les documents."
            );
          } else {
            const bestPassage = section.passages[0];
            featuredKeys.add(featuredKey(bestPassage));
            addFeaturedPassage(block, bestPassage, terms);
          }
          reply.appendChild(block);
        });
      } else if (result.answer) {
        const block = document.createElement("section");
        block.className = "dochub-assistant__answer-section";
        addText(block, "h2", "dochub-assistant__answer-title", "Réponse");
        featuredKeys.add(featuredKey(result.answer));
        addFeaturedPassage(block, result.answer, terms);
        reply.appendChild(block);
      } else {
        addText(
          reply,
          "p",
          "dochub-assistant__empty-message",
          "Aucun contenu pertinent trouvé dans les documents."
        );
      }

      addOtherPassages(
        reply,
        result.documents || [],
        result.sections || [],
        featuredKeys,
        terms
      );
      addAttribution(reply, result.generated === true);
      makeCollapsible(reply, true, "Réduire la réponse", "Afficher la réponse");
      replies.appendChild(reply);
    }

    function makeCollapsible(container, open, openLabel, closedLabel) {
      const details = document.createElement("details");
      details.open = open;
      const toggle = common.createElement(
        "summary",
        "dochub-assistant__toggle",
        open ? openLabel : closedLabel
      );
      details.append(toggle, ...container.childNodes);
      details.addEventListener("toggle", function () {
        toggle.textContent = details.open ? openLabel : closedLabel;
      });
      container.appendChild(details);
    }

    function addError(message, retry) {
      const reply = document.createElement("article");
      reply.className = "dochub-assistant__reply";
      addText(reply, "p", "dochub-assistant__error", message);
      if (retry) common.addRetryButton(reply, form);
      addAttribution(reply);
      replies.appendChild(reply);
      return reply;
    }

    function addQuestion(question) {
      resetButton.hidden = false;
      return addText(
        replies,
        "p",
        "dochub-assistant__question",
        question
      );
    }

    function addExchangeResult(question, result) {
      const understood = result.question || question;
      if (understood !== question) {
        addText(
          replies,
          "p",
          "dochub-assistant__understood",
          "Question comprise : " + understood
        );
      }
      addResults(result, understood);
      if (result.generated) {
        history.push({ question: understood, answer: result.answer });
        history = history.slice(-historyLimit);
      }
    }

    // The server keeps the conversation until logout: show it again, with
    // only the last answer open.
    JSON.parse(
      document.getElementById("dochub-conversation").textContent
    ).forEach(function (exchange) {
      replies.querySelectorAll(".dochub-assistant__reply > details").forEach(
        function (details) {
          details.open = false;
        }
      );
      addQuestion(exchange.question);
      addExchangeResult(exchange.question, exchange.result);
    });

    resetButton.addEventListener("click", async function () {
      resetButton.disabled = true;
      try {
        const response = await fetch(panel.dataset.resetUrl, {
          method: "POST",
          headers: { "X-CSRFToken": csrfToken },
        });
        if (!response.ok) throw new Error("reset");
      } catch (error) {
        addError("La conversation n'a pas pu être effacée. Réessayez.");
        return;
      } finally {
        resetButton.disabled = false;
      }
      history = [];
      failedElements = [];
      common.clearChildren(replies);
      resetButton.hidden = true;
      questionInput.value = "";
      questionInput.focus();
    });

    questionInput.addEventListener("keydown", function (event) {
      if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
      event.preventDefault();
      if (!submitButton.disabled) form.requestSubmit();
    });

    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      const question = questionInput.value.trim();
      if (!question) {
        questionInput.focus();
        return;
      }

      failedElements.forEach(function (element) {
        element.remove();
      });
      failedElements = [];
      const questionElement = addQuestion(question);
      questionElement.scrollIntoView({ block: "start" });
      resetButton.disabled = true;
      loadingNote.hidden = true;
      loadingNote.textContent = "";
      loading.hidden = false;
      replies.setAttribute("aria-busy", "true");
      common.setButtonBusy(
        submitButton,
        true,
        "Rechercher",
        "Recherche en cours…"
      );
      try {
        const request = await common.requestJson(
          panel.dataset.askUrl,
          {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-CSRFToken": csrfToken,
            },
            body: JSON.stringify({ question: question, history: history }),
          },
          function () {
            loadingNote.textContent =
              "La première recherche peut prendre quelques secondes.";
            loadingNote.hidden = false;
          }
        );
        const response = request.response;
        const result = request.data;
        if (!response.ok) {
          failedElements = [
            questionElement,
            addError(
              result.message || "La recherche a échoué. Réessayez.",
              true
            ),
          ];
        } else {
          addExchangeResult(question, result);
          questionInput.value = "";
        }
      } catch (error) {
        failedElements = [
          questionElement,
          addError(
            error.timedOut
              ? "La recherche prend trop de temps."
              : "La recherche n'a pas pu aboutir. Vérifiez votre connexion.",
            true
          ),
        ];
      } finally {
        loading.hidden = true;
        replies.setAttribute("aria-busy", "false");
        resetButton.disabled = false;
        common.setButtonBusy(submitButton, false, "Rechercher", "");
        questionInput.focus();
      }
    });
  }
})();
