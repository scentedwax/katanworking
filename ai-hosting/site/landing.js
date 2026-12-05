// Лендинг: подставляет название и контакты из config.js и отправляет заявку на /lead.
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
  if (S.demoEnabled === false) all("[data-demo]").forEach((el) => (el.hidden = true));

  // --- в примере кода показываем адрес, на котором открыт сайт ---
  const origin = location.protocol.startsWith("http") ? location.origin : "https://ваш-домен.ru";
  all("[data-origin]").forEach((el) => (el.textContent = api || origin));

  // --- форма заявки ---
  const form = $("lead-form");
  if (!form) return;
  const status = $("lead-status");
  const submit = $("lead-submit");
  const ERRORS = {
    consent_required: "Нужно согласие на обработку персональных данных.",
    invalid_field: "Проверьте поля: имя и контакт обязательны, остальное не должно быть слишком длинным.",
    rate_limit_exceeded: "С вашего адреса уже отправлено много заявок. Попробуйте позже или напишите нам на почту.",
  };
  const say = (text, isError = false) => {
    status.textContent = text;
    status.classList.toggle("status--error", isError);
  };

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!form.reportValidity()) return;
    submit.disabled = true;
    say("Отправляем…");
    const value = (id) => $(id).value.trim();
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
