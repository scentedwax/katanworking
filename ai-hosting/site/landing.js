// Лендинг: подставляет название и контакты из config.js и принимает заявки.
// Два режима (SITE.mode). С шлюзом заявка уходит на /lead, демо-чат работает. Без шлюза (например, на GitHub Pages)
// сайт самодостаточен: демо скрыто, а заявка собирается в готовое письмо или сообщение, которое посетитель отправляет сам.
// По умолчанию ("auto") режим определяется по ответу /healthz.
(() => {
  const S = window.SITE || {};
  const api = (S.apiBase || "").replace(/\/$/, "");
  const $ = (id) => document.getElementById(id);
  const all = (sel) => document.querySelectorAll(sel);

  // --- название, контакты, реквизиты ---
  if (S.brand) {
    all("[data-brand]").forEach((el) => (el.textContent = S.brand));
    if (document.body.dataset.page === "landing") document.title = `${S.brand}: приватный ИИ для бизнеса`;
  }
  all("[data-company]").forEach((el) => (el.textContent = S.company || ""));
  all("[data-year]").forEach((el) => (el.textContent = new Date().getFullYear()));
  all("a[data-email]").forEach((a) => {
    a.href = `mailto:${S.email}`;
    a.textContent = S.email;
  });
  if (S.telegram) {
    all("a[data-telegram]").forEach((a) => {
      a.href = `https://t.me/${S.telegram}`;
      a.textContent = `@${S.telegram}`;
    });
    all("[data-telegram-wrap]").forEach((el) => (el.hidden = false));
  }

  const form = $("lead-form");
  const demoLinks = all("[data-demo]");
  if (!form && !demoLinks.length) return;

  // --- есть ли шлюз: от этого зависят демо, адрес в примере кода и способ отправки заявки ---
  const detectGateway = async () => {
    if (S.mode === "gateway") return true;
    if (S.mode === "static") return false;
    try {
      const body = await (await fetch(`${api}/healthz`, { cache: "no-store" })).json();
      return typeof body.status === "string";   // 200 и 503 («бэкенд лежит») оба говорят, что шлюз на месте
    } catch {
      return false;                              // 404, не JSON, нет сети, открыто с диска: шлюза нет
    }
  };
  demoLinks.forEach((el) => (el.hidden = true)); // пока не знаем, не показываем ссылку, которая может не открыться
  const gateway = detectGateway();
  gateway.then((yes) => {
    demoLinks.forEach((el) => (el.hidden = !yes || S.demoEnabled === false));
    const origin = location.protocol.startsWith("http") ? location.origin : "https://ваш-домен.ru";
    const shown = api || (yes ? origin : "https://‹адрес выдадим на пилоте›");
    all("[data-origin]").forEach((el) => (el.textContent = shown));
  });

  if (!form) return;
  const status = $("lead-status");
  const submit = $("lead-submit");
  const value = (id) => $(id).value.trim();
  const ERRORS = {
    consent_required: "Нужно согласие на обработку персональных данных.",
    invalid_field: "Проверьте поля: имя и контакт обязательны, остальное не должно быть слишком длинным.",
    rate_limit_exceeded: "С вашего адреса уже отправлено много заявок. Попробуйте позже или напишите нам на почту.",
  };
  const say = (text, isError = false) => {
    status.textContent = text;
    status.classList.toggle("status--error", isError);
  };

  // --- без шлюза: готовое письмо / сообщение ---
  const make = (tag, text, className) => {
    const el = document.createElement(tag);
    if (text) el.textContent = text;
    if (className) el.className = className;
    return el;
  };
  const requestText = () => [
    "Заявка на пилот",
    `Имя: ${value("f-name")}`,
    value("f-company") && `Компания: ${value("f-company")}`,
    `Контакт: ${value("f-contact")}`,
    value("f-message") && `Задача: ${value("f-message")}`,
  ].filter(Boolean).join("\n");

  const copyText = async (text, field) => {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      field.select();
      try { return document.execCommand("copy"); } catch { return false; }
    }
  };

  const showManualRequest = () => {
    const text = requestText();
    const box = $("lead-thanks");
    form.hidden = true;
    box.replaceChildren();
    box.append(
      make("h3", "Заявка собрана — осталось её отправить"),
      make("p", "У сайта нет собственного сервера, поэтому заявка не отправляется сама: она уйдёт из вашей почты или Telegram.", "muted"),
    );
    const field = make("textarea", "", "request-text");
    field.readOnly = true;
    field.rows = 6;
    field.value = text;
    field.setAttribute("aria-label", "Текст заявки");
    const note = make("p", "", "status");
    note.setAttribute("role", "status");
    const actions = make("div", "", "cta");
    const copyButton = make("button", "Скопировать текст", "btn");
    copyButton.type = "button";
    copyButton.addEventListener("click", async () => {
      note.textContent = (await copyText(text, field)) ? "Текст скопирован." : "Не удалось скопировать: выделите текст выше и скопируйте вручную.";
    });
    if (S.email) {
      const subject = encodeURIComponent(`Заявка на пилот: ${value("f-company") || value("f-name")}`);
      const mail = make("a", "Отправить по почте", "btn btn--signal");
      mail.href = `mailto:${S.email}?subject=${subject}&body=${encodeURIComponent(text)}`;
      actions.append(mail);
    }
    if (S.telegram) {
      const tg = make("a", "Написать в Telegram", "btn");
      tg.href = `https://t.me/${S.telegram}`;
      tg.target = "_blank";
      tg.rel = "noopener";
      tg.addEventListener("click", async () => {
        note.textContent = (await copyText(text, field)) ? "Текст скопирован: вставьте его в чат." : "Скопируйте текст выше и вставьте в чат.";
      });
      actions.append(tg);
    }
    actions.append(copyButton);
    box.append(field, actions, note);
    box.hidden = false;
    box.focus();
  };

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!form.reportValidity()) return;
    submit.disabled = true;
    if (!(await gateway)) {
      submit.disabled = false;
      showManualRequest();
      return;
    }
    say("Отправляем…");
    try {
      const res = await fetch(`${api}/lead`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: value("f-name"), company: value("f-company"), contact: value("f-contact"),
          message: value("f-message"), consent: $("f-consent").checked, website: value("f-website"),
        }),
      });
      if (res.ok) {
        form.hidden = true;
        const thanks = $("lead-thanks");
        thanks.hidden = false;
        thanks.focus();
        return;
      }
      const code = ((await res.json().catch(() => ({}))).error || {}).code;
      say(ERRORS[code] || "Не удалось отправить заявку. Попробуйте ещё раз или напишите нам на почту.", true);
    } catch {
      say("Нет связи с сервером. Проверьте интернет и попробуйте ещё раз.", true);
    } finally {
      submit.disabled = false;
    }
  });
})();
