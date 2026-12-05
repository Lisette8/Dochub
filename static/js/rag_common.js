(function () {
  "use strict";

  const stopWords = new Set(
    "a au aux avec ce ceci cela ces cet cette de des du elle elles en et eux il ils je la le les leur lui ma mais me même mes moi mon ne nos notre nous on ou où par pas pour qu que quel quelle quels quelles qui quoi sa sans se ses son sont sous sur ta te tes toi ton tu un une vos votre vous y"
      .split(" ")
  );

  function createElement(tagName, className, text) {
    const element = document.createElement(tagName);
    if (className) element.className = className;
    if (text !== undefined && text !== null) element.textContent = String(text);
    return element;
  }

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
        const mark = createElement("mark", "", piece);
        container.appendChild(mark);
      } else {
        container.appendChild(document.createTextNode(piece));
      }
    });
  }

  function clearChildren(element) {
    while (element.firstChild) element.removeChild(element.firstChild);
  }

  function appendExpandableText(container, text, terms, limit) {
    const passage = String(text || "");
    const maxLength = limit || 250;
    const excerpt = createElement("p", "rag-excerpt");
    const toggle = createElement("button", "rag-excerpt__toggle");
    toggle.type = "button";
    toggle.setAttribute("aria-expanded", "false");

    function render(expanded) {
      clearChildren(excerpt);
      const truncated = !expanded && passage.length > maxLength;
      let displayed = passage;
      if (truncated) {
        let end = passage.lastIndexOf(" ", maxLength);
        if (end <= 0) end = maxLength;
        displayed = passage.slice(0, end) + "…";
      }
      appendHighlightedText(excerpt, displayed, terms);
      toggle.hidden = !passage || passage.length <= maxLength;
      toggle.textContent = expanded ? "Voir moins" : "Voir plus";
      toggle.setAttribute("aria-expanded", String(expanded));
    }

    render(false);
    toggle.addEventListener("click", function () {
      render(toggle.getAttribute("aria-expanded") !== "true");
    });
    container.appendChild(excerpt);
    container.appendChild(toggle);
    return { excerpt: excerpt, toggle: toggle };
  }

  function requestJson(url, options, onSlow) {
    const controller = new AbortController();
    let timedOut = false;
    const slowTimer = setTimeout(onSlow, 8000);
    const timeoutTimer = setTimeout(function () {
      timedOut = true;
      controller.abort();
    }, 30000);

    return fetch(url, Object.assign({}, options, { signal: controller.signal }))
      .then(async function (response) {
        return { response: response, data: await response.json() };
      })
      .catch(function (error) {
        if (timedOut) {
          const timeoutError = new Error("Recherche trop longue.");
          timeoutError.timedOut = true;
          throw timeoutError;
        }
        throw error;
      })
      .finally(function () {
        clearTimeout(slowTimer);
        clearTimeout(timeoutTimer);
      });
  }

  function setButtonBusy(button, busy, idleLabel, busyLabel) {
    clearChildren(button);
    button.disabled = busy;
    if (busy) {
      const spinner = createElement("span", "spinner spinner--small");
      spinner.setAttribute("aria-hidden", "true");
      button.appendChild(spinner);
    }
    button.appendChild(
      document.createTextNode(busy ? busyLabel : idleLabel)
    );
  }

  function addRetryButton(parent, form) {
    const button = createElement("button", "btn secondary", "Réessayer");
    button.type = "button";
    button.addEventListener("click", function () {
      form.requestSubmit();
    });
    parent.appendChild(button);
    return button;
  }

  window.RagCommon = {
    addRetryButton: addRetryButton,
    appendExpandableText: appendExpandableText,
    appendHighlightedText: appendHighlightedText,
    clearChildren: clearChildren,
    createElement: createElement,
    questionTerms: questionTerms,
    requestJson: requestJson,
    setButtonBusy: setButtonBusy,
  };
})();
