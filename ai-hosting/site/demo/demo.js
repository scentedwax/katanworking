// Демо-чат: отправляет историю на /demo/chat и выводит ответ по мере генерации (SSE).
// Тексты вставляются через textContent, а не innerHTML: ответ модели не может внедрить разметку или скрипт.
(() => {
  const S = window.SITE || {};
  const api = (S.apiBase || "").replace(/\/$/, "");
  const $ = (id) => document.getElementById(id);
  const log = $("log"), form = $("composer"), input = $("input"), send = $("send"), stop = $("stop");
  const counter = $("counter"), chips = $("chips");
  const MAX = Number(input.maxLength) || 1500;
  const GREETING = log.firstElementChild;

  if (S.brand) {
    document.querySelectorAll("[data-brand]").forEach((el) => (el.textContent = S.brand));
    document.title = `Демо-чат: ${S.brand}`;
  }

  const ERRORS = {
    demo_limit_reached: "Вы отправляете слишком часто. Подождите минуту и попробуйте снова: в демо ограничено число сообщений.",
    demo_budget_exhausted: "Демо на сегодня исчерпано. Оставьте заявку на пилот, и мы дадим полноценный доступ.",
    server_overloaded: "Сервер сейчас занят другими запросами. Повторите через несколько секунд.",
    backend_unavailable: "Модель сейчас недоступна. Попробуйте позже.",
    backend_error: "Модель сейчас недоступна. Попробуйте позже.",
    demo_input_too_long: "Сообщение слишком длинное для демо. Сократите его.",
    request_too_large: "Сообщение слишком длинное для демо. Сократите его.",
    not_found: "Демо сейчас отключено.",
  };

  let history = [];       // то, что отправляем модели: {role, content}
  let controller = null;  // AbortController текущего запроса

  class ApiFailure extends Error {
    constructor(code) { super(code); this.code = code; }
  }

  function bubble(role, text, extra = "", label = null) {
    const wrap = document.createElement("div");
    wrap.className = `msg msg--${role} ${extra}`.trim();
    const who = document.createElement("span");
    who.className = "msg__who mono";
    who.textContent = label || (role === "user" ? "вы" : "модель");
    const body = document.createElement("div");
    body.className = "msg__body";
    body.textContent = text;
    wrap.append(who, body);
    log.append(wrap);
    log.scrollTop = log.scrollHeight;
    return { wrap, body };
  }

  function setBusy(busy) {
    send.hidden = busy;
    stop.hidden = !busy;
    input.disabled = busy;
    if (!busy) input.focus();
  }

  function autosize() {
    input.style.height = "auto";
    input.style.height = `${Math.min(input.scrollHeight, 160)}px`;
    counter.textContent = `${input.value.length} / ${MAX}`;
  }

  async function readStream(res, onText) {
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let nl;
      while ((nl = buffer.indexOf("\n")) >= 0) {
        const line = buffer.slice(0, nl).trim();
        buffer = buffer.slice(nl + 1);
        if (!line.startsWith("data:")) continue;
        const data = line.slice(5).trim();
        if (!data || data === "[DONE]") continue;
        let event;
        try { event = JSON.parse(data); } catch { continue; }
        if (event.error) throw new ApiFailure(event.error.code);
        const piece = event.choices && event.choices[0] && event.choices[0].delta && event.choices[0].delta.content;
        if (piece) onText(piece);
      }
    }
  }

  async function ask(text) {
    if (controller) return;
    chips.hidden = true;
    bubble("user", text);
    history.push({ role: "user", content: text });
    const reply = bubble("assistant", "", "msg--pending");
    controller = new AbortController();
    setBusy(true);
    let answer = "";
    try {
      const res = await fetch(`${api}/demo/chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ messages: history.slice(-10) }),
        signal: controller.signal,
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new ApiFailure((body.error || {}).code);
      }
      await readStream(res, (piece) => {
        answer += piece;
        reply.body.textContent = answer;
        log.scrollTop = log.scrollHeight;
      });
      if (!answer.trim()) throw new ApiFailure("empty");
      history.push({ role: "assistant", content: answer });
    } catch (error) {
      if (error.name === "AbortError") {
        if (answer.trim()) history.push({ role: "assistant", content: answer });
        else { history.pop(); reply.wrap.remove(); }
      } else {
        // Неудавшееся сообщение убираем из истории и возвращаем в поле ввода, чтобы можно было повторить.
        if (!answer.trim()) {
          history.pop();
          input.value = text;
          reply.wrap.remove();
        } else {
          history.push({ role: "assistant", content: answer });
        }
        const note = bubble("assistant", ERRORS[error.code] || "Не получилось получить ответ. Попробуйте ещё раз.", "msg--error", "система");
        note.wrap.setAttribute("role", "alert");
      }
    } finally {
      reply.wrap.classList.remove("msg--pending");
      controller = null;
      setBusy(false);
      autosize();
    }
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text) return;
    input.value = "";
    ask(text);
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  input.addEventListener("input", autosize);
  stop.addEventListener("click", () => controller && controller.abort());
  chips.addEventListener("click", (event) => {
    const chip = event.target.closest(".chip");
    if (chip) ask(chip.textContent);
  });
  $("reset").addEventListener("click", () => {
    if (controller) controller.abort();
    history = [];
    log.replaceChildren(GREETING);
    chips.hidden = false;
    input.value = "";
    autosize();
    input.focus();
  });
  autosize();
})();
