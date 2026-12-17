"""Обработчик формы заявки: проверяет поля и пересылает заявку в Telegram и на почту.

Только стандартная библиотека Python, ничего устанавливать не нужно.
Настройки берутся из переменных окружения (на сервере они лежат в файле .env):

    TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID   куда слать заявки в Telegram
    SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, LEAD_EMAIL_TO   куда слать на почту
    SERVE_STATIC=1   отдавать страницы из папки site (для запуска на своём компьютере)
    TRUST_PROXY=1    брать адрес посетителя из X-Forwarded-For (на сервере за Caddy)

Если ни Telegram, ни почта не настроены, заявка просто печатается в журнал:
так удобно проверять форму у себя на компьютере.
"""

from __future__ import annotations

import html
import json
import logging
import os
import smtplib
import ssl
import threading
import time
import urllib.parse
import urllib.request
from email.message import EmailMessage
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

log = logging.getLogger("lead")

SITE_DIR = Path(__file__).resolve().parent.parent / "site"
MAX_BODY = 16 * 1024  # больше форма не бывает, остальное отбрасываем

LIMITS = {"name": (1, 100), "contact": (3, 200), "message": (10, 3000)}
ERRORS = {
    "name": "Напишите, как к вам обращаться.",
    "contact": "Оставьте Telegram или почту, иначе не получится ответить.",
    "message": "Опишите задачу хотя бы одним предложением.",
}

RATE_WINDOW = 10 * 60  # секунд
RATE_MAX = 5           # заявок с одного адреса за окно


def validate(fields: dict[str, str]) -> tuple[dict[str, str] | None, str | None]:
    """Возвращает (чистые поля, None) или (None, текст ошибки для человека)."""
    clean = {}
    for name, (lo, hi) in LIMITS.items():
        value = " ".join(fields.get(name, "").split()) if name != "message" else fields.get(name, "").strip()
        if not lo <= len(value) <= hi:
            return None, ERRORS[name]
        clean[name] = value
    return clean, None


def is_bot(fields: dict[str, str]) -> bool:
    """Скрытое поле website человек не видит. Если оно заполнено, это бот."""
    return bool(fields.get("website", "").strip())


class RateLimiter:
    def __init__(self, window: int = RATE_WINDOW, limit: int = RATE_MAX, clock=time.monotonic):
        self.window, self.limit, self.clock = window, limit, clock
        self.hits: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = self.clock()
        with self.lock:
            recent = [t for t in self.hits.get(key, []) if now - t < self.window]
            if len(recent) >= self.limit:
                self.hits[key] = recent
                return False
            recent.append(now)
            self.hits[key] = recent
            return True


def lead_text(lead: dict[str, str]) -> str:
    return f"Новая заявка с сайта\n\nИмя: {lead['name']}\nКонтакт: {lead['contact']}\n\n{lead['message']}"


def send_telegram(lead: dict[str, str]) -> bool | None:
    """None: не настроено. True/False: удалось или нет."""
    token, chat_id = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return None
    text = (
        "<b>Новая заявка с сайта</b>\n\n"
        f"<b>Имя:</b> {html.escape(lead['name'])}\n"
        f"<b>Контакт:</b> {html.escape(lead['contact'])}\n\n"
        f"{html.escape(lead['message'])}"
    )
    body = json.dumps({"chat_id": chat_id, "text": text, "parse_mode": "HTML"}).encode()
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=body,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response).get("ok") is True
    except Exception as error:  # в журнал пишем только тип ошибки: в адресе запроса есть токен
        log.error("Telegram: не удалось отправить (%s)", type(error).__name__)
        return False


def send_email(lead: dict[str, str]) -> bool | None:
    host, to = os.environ.get("SMTP_HOST"), os.environ.get("LEAD_EMAIL_TO")
    user, password = os.environ.get("SMTP_USER"), os.environ.get("SMTP_PASSWORD")
    if not host or not to or not user or not password:
        return None
    port = int(os.environ.get("SMTP_PORT", "465"))
    message = EmailMessage()
    message["Subject"] = f"Заявка с сайта: {lead['name']}"
    message["From"] = user
    message["To"] = to
    if "@" in lead["contact"]:
        message["Reply-To"] = lead["contact"]
    message.set_content(lead_text(lead))
    try:
        context = ssl.create_default_context()
        if port == 465:
            with smtplib.SMTP_SSL(host, port, context=context, timeout=15) as smtp:
                smtp.login(user, password)
                smtp.send_message(message)
        else:
            with smtplib.SMTP(host, port, timeout=15) as smtp:
                smtp.starttls(context=context)
                smtp.login(user, password)
                smtp.send_message(message)
        return True
    except Exception as error:
        log.error("Почта: не удалось отправить (%s)", type(error).__name__)
        return False


def deliver(lead: dict[str, str]) -> bool:
    """Заявка считается доставленной, если дошла хотя бы одним путём."""
    results = [send_telegram(lead), send_email(lead)]
    if all(r is None for r in results):
        log.warning("Telegram и почта не настроены, заявка только в журнале:\n%s", lead_text(lead))
        return True
    return any(r is True for r in results)


limiter = RateLimiter()


class Handler(SimpleHTTPRequestHandler):
    server_version = "lead"
    sys_version = ""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(SITE_DIR), **kwargs)

    # --- ответы ---
    def reply_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def reply(self, status: int, ok: bool, error: str | None = None) -> None:
        if "application/json" in self.headers.get("Accept", ""):
            self.reply_json(status, {"ok": True} if ok else {"ok": False, "error": error})
            return
        # Форма отправлена без JavaScript: возвращаем человека на страницу.
        if ok:
            self.send_response(303)
            self.send_header("Location", "/?sent=1#contact")
            self.end_headers()
        else:
            body = f"<p>{html.escape(error or 'Ошибка')}</p><p><a href='/#contact'>Вернуться к форме</a></p>".encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def client_ip(self) -> str:
        if os.environ.get("TRUST_PROXY") == "1":
            forwarded = self.headers.get("X-Forwarded-For", "")
            if forwarded:
                return forwarded.split(",")[0].strip()
        return self.client_address[0]

    # --- маршруты ---
    def do_GET(self) -> None:
        if self.path == "/api/health":
            self.reply_json(200, {"ok": True})
        elif os.environ.get("SERVE_STATIC") == "1":
            super().do_GET()
        else:
            self.reply_json(404, {"ok": False, "error": "Не найдено"})

    def do_HEAD(self) -> None:
        if os.environ.get("SERVE_STATIC") == "1":
            super().do_HEAD()
        else:
            self.send_response(404)
            self.end_headers()

    def send_error(self, code, message=None, explain=None):
        # Своя страница 404 при локальном запуске (на сервере её отдаёт Caddy).
        page = SITE_DIR / "404.html"
        if code == 404 and page.exists():
            body = page.read_bytes()
            self.send_response(404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            return
        super().send_error(code, message, explain)

    def do_POST(self) -> None:
        if self.path != "/api/lead":
            self.reply_json(404, {"ok": False, "error": "Не найдено"})
            return

        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            self.reply(413, False, "Слишком длинная заявка. Сократите текст.")
            return
        raw = self.rfile.read(length)
        fields = parse_form(self.headers.get("Content-Type", ""), raw)

        if is_bot(fields):
            # Боту отвечаем «успешно», чтобы он не пробовал снова. Никуда не отправляем.
            log.info("Заявка от бота отброшена")
            self.reply(200, True)
            return
        if not limiter.allow(self.client_ip()):
            self.reply(429, False, "Слишком много заявок подряд. Попробуйте через 10 минут или напишите на почту.")
            return
        lead, error = validate(fields)
        if error:
            self.reply(400, False, error)
            return
        if not deliver(lead):
            self.reply(502, False, "Не получилось отправить. Напишите на почту hello@sokolova.example.")
            return
        log.info("Заявка доставлена")
        self.reply(200, True)

    def log_message(self, format, *args):  # журнал без адресов посетителей
        log.debug(format, *args)


def parse_form(content_type: str, raw: bytes) -> dict[str, str]:
    """Понимает обычную форму и multipart, который присылает fetch с FormData."""
    if content_type.startswith("application/x-www-form-urlencoded"):
        pairs = urllib.parse.parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True)
        return {k: v[0] for k, v in pairs.items()}
    if content_type.startswith("multipart/form-data"):
        from email.parser import BytesParser
        from email.policy import HTTP

        message = BytesParser(policy=HTTP).parsebytes(
            b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + raw
        )
        fields = {}
        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if name and not part.get_filename():
                # Браузер не указывает кодировку у частей формы, страница в UTF-8: декодируем сами.
                payload = part.get_payload(decode=True) or b""
                fields[name] = payload.decode("utf-8", "replace")
        return fields
    if content_type.startswith("application/json"):
        try:
            data = json.loads(raw)
            return {k: str(v) for k, v in data.items()} if isinstance(data, dict) else {}
        except ValueError:
            return {}
    return {}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8090"))
    server = ThreadingHTTPServer((host, port), Handler)
    log.info("Слушаю http://%s:%s", host, port)
    server.serve_forever()


if __name__ == "__main__":
    # На своём компьютере сервер сам отдаёт страницы. На сервере это делает Caddy (APP_ENV=production).
    if os.environ.get("APP_ENV") != "production":
        os.environ.setdefault("SERVE_STATIC", "1")
    main()
