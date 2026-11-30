/**
 * POST actions on work cards («Взять в работу», «Взять диалог»).
 * Buttons are type=button inside the changelist form — a plain submit would
 * post the bulk-action form instead. Fetch the endpoint with CSRF and follow
 * its redirect server-side; on success navigate where the endpoint sent us.
 */
(function () {
  "use strict";

  function getCookie(name) {
    const m = document.cookie.match(new RegExp("(?:^|; )" + name + "=([^;]*)"));
    return m ? decodeURIComponent(m[1]) : "";
  }

  document.addEventListener("click", function (event) {
    const target = event.target;
    if (!(target instanceof Element)) {
      return;
    }
    const button = target.closest("[data-hoocon-post-action]");
    if (!(button instanceof HTMLButtonElement) || button.disabled) {
      return;
    }
    const url = button.getAttribute("data-hoocon-post-action");
    if (!url) {
      return;
    }
    event.preventDefault();
    button.disabled = true;
    const label = button.textContent;
    button.textContent = "Секунду…";
    const body = new URLSearchParams();
    body.set("next", window.location.pathname + window.location.search);
    fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "X-CSRFToken": getCookie("csrftoken"),
        "X-Requested-With": "XMLHttpRequest",
        "Content-Type": "application/x-www-form-urlencoded",
      },
      body: body.toString(),
    })
      .then(function (res) {
        if (res.ok) {
          if (res.redirected) {
            window.location.href = res.url;
          } else {
            window.location.reload();
          }
          return;
        }
        button.disabled = false;
        button.textContent = label;
        if (res.status === 403) {
          window.alert("Нет прав на это действие.");
        } else {
          window.alert("Не удалось выполнить действие. Обновите страницу.");
        }
      })
      .catch(function () {
        button.disabled = false;
        button.textContent = label;
        window.alert("Сеть не ответила. Попробуйте ещё раз.");
      });
  });

  /* ---- Mass actions in card mode --------------------------------------
     Unfold's actions widget counts only «tr input.action-select». In card
     mode there are no rows, so the counter stuck at 0 and «select all» was
     missing. Mirror the count here and add a page-wide toggle. */
  function pluralObjects(n) {
    const mod10 = n % 10;
    const mod100 = n % 100;
    if (mod10 === 1 && mod100 !== 11) return "объект";
    if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return "объекта";
    return "объектов";
  }

  function cardBoxes() {
    /* Rows/kanban mode keeps the phone-only card copy in DOM but hidden;
       those inputs must not count while the real table handles selection. */
    return Array.from(document.querySelectorAll(".hoocon-wl__cards input.action-select")).filter(
      (b) => b.offsetParent !== null
    );
  }

  function syncCardsCounter() {
    const boxes = cardBoxes();
    if (!boxes.length) return;
    const counter = document.querySelector(".action-counter");
    if (!counter) return;
    const total = counter.getAttribute("data-actions-icnt") || "";
    const n = boxes.filter((b) => b.checked).length;
    counter.textContent = "Выбрано " + n + " " + pluralObjects(n) + " из " + total + " ";
    const toggle = document.getElementById("hoocon-cards-select-all");
    if (toggle) {
      toggle.textContent = n === boxes.length && boxes.length > 0 ? "Снять выбор" : "Выбрать все";
    }
  }

  function bindSelectAll(btn) {
    if (btn.dataset.hooconBound === "1") return;
    btn.dataset.hooconBound = "1";
    btn.addEventListener("click", function () {
      const boxes = cardBoxes();
      const target = !(boxes.length && boxes.every((b) => b.checked));
      boxes.forEach((b) => {
        b.checked = target;
      });
      syncCardsCounter();
    });
  }

  function ensureSelectAll() {
    const existing = document.getElementById("hoocon-cards-select-all");
    if (existing) {
      bindSelectAll(existing);
      return;
    }
    if (!cardBoxes().length) return;
    const counter = document.querySelector(".action-counter");
    if (!counter || !counter.parentElement) return;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.id = "hoocon-cards-select-all";
    btn.className = "hoocon-wl__select-all";
    btn.textContent = "Выбрать все";
    bindSelectAll(btn);
    counter.parentElement.appendChild(btn);
  }

  document.addEventListener("change", function (event) {
    const target = event.target;
    if (target instanceof HTMLInputElement && target.classList.contains("action-select")) {
      syncCardsCounter();
    }
  });
  document.addEventListener("DOMContentLoaded", function () {
    ensureSelectAll();
    syncCardsCounter();
  });
  ensureSelectAll();
})();
