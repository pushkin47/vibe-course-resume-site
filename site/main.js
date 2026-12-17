// Отправка заявки без перезагрузки страницы.
// Если JavaScript выключен, форма уходит обычным способом и сервер возвращает человека на страницу.
const form = document.querySelector(".form");
const status = form.querySelector(".form__status");
const button = form.querySelector("button[type=submit]");

const RULES = {
  name: { min: 1, max: 100, text: "Напишите, как к вам обращаться." },
  contact: { min: 3, max: 200, text: "Оставьте Telegram или почту, иначе не получится ответить." },
  message: { min: 10, max: 3000, text: "Опишите задачу хотя бы одним предложением." },
};

function show(text, state) {
  status.textContent = text;
  status.dataset.state = state;
}

function check() {
  let firstBad = null;
  for (const [name, rule] of Object.entries(RULES)) {
    const input = form.elements[name];
    const len = input.value.trim().length;
    const bad = len < rule.min || len > rule.max;
    input.setAttribute("aria-invalid", bad ? "true" : "false");
    if (bad && !firstBad) firstBad = { input, text: rule.text };
  }
  return firstBad;
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (button.disabled) return; // защита от двойного нажатия

  const bad = check();
  if (bad) {
    show(bad.text, "error");
    bad.input.focus();
    return;
  }

  button.disabled = true;
  show("Отправляем…", "progress");

  try {
    const response = await fetch(form.action, {
      method: "POST",
      headers: { Accept: "application/json" },
      body: new FormData(form),
    });
    const data = await response.json().catch(() => ({}));
    if (response.ok) {
      form.reset();
      for (const name of Object.keys(RULES)) form.elements[name].removeAttribute("aria-invalid");
      show("Заявка отправлена. Отвечу в течение рабочего дня.", "ok");
    } else {
      show(data.error || "Не получилось отправить. Напишите на почту hello@sokolova.example.", "error");
    }
  } catch {
    show("Нет связи с сервером. Проверьте интернет или напишите на почту hello@sokolova.example.", "error");
  } finally {
    button.disabled = false;
  }
});

// Возврат после отправки без JavaScript: /?sent=1#contact
if (new URLSearchParams(location.search).get("sent") === "1") {
  show("Заявка отправлена. Отвечу в течение рабочего дня.", "ok");
}
