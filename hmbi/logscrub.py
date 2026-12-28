"""Redact credentials from every log line the app writes.

httpx logs each request URL at INFO, and a Telegram Bot API URL carries the
bot token in its path (`/bot<id>:<secret>/getMe`), so every token check put a
working token into the container log and from there into journald (found
live in hmbi#8, phase 3). An `HTTPStatusError` repeats the URL in its message,
so silencing httpx's INFO alone is not enough: a failed poll logs it again
through `logger.exception`. The formatter is the one place every line passes.
"""
import logging
import re

_PATTERNS = [
    (re.compile(r"bot\d+:[A-Za-z0-9_-]{20,}"), "bot<redacted>"),
    # A display key rides in `?key=` (hmbi#101), and uvicorn's access log
    # prints the query string. The prefix catches it wherever it appears.
    (re.compile(r"hmbd_[A-Za-z0-9_-]{8,}"), "hmbd_<redacted>"),
    (re.compile(r"([?&]key=)[^&\s\"]+"), r"\1<redacted>"),
    (re.compile(r"(?i)(api[_-]?key|token|authorization)(\"?\s*[:=]\s*\"?)(Bearer\s+)?[A-Za-z0-9._-]{12,}"),
     r"\1\2<redacted>"),
]


def scrub(text: str) -> str:
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


class ScrubbingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return scrub(super().format(record))


def install(level: int = logging.INFO) -> None:
    fmt = ScrubbingFormatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=level)
    for handler in root.handlers:
        handler.setFormatter(fmt)
    # Request lines are noise at INFO and were the leak; failures still log.
    logging.getLogger("httpx").setLevel(logging.WARNING)
