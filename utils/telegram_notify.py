"""Send a personal Telegram message (and optionally an HTML report) to one linked user.

The bot token and the user -> chat mapping already exist for the Jenkins bot:
  * token: ~/.config/senao-telegram/bot.env  (TELEGRAM_BOT_TOKEN)
  * chats: Jenkins credential ``telegram-user-chats`` (set by sending ``/link <user>``
    to the bot in a private chat), read through scripts/telegram_build_bot.py.
Nothing secret is printed or logged here.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOT_ENV = Path.home() / ".config" / "senao-telegram" / "bot.env"


def _token() -> str:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if token:
        return token
    for line in BOT_ENV.read_text().splitlines():
        if line.startswith("TELEGRAM_BOT_TOKEN="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError("TELEGRAM_BOT_TOKEN not found")


def _personal_chat(jenkins_user: str) -> str:
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import telegram_build_bot as bot  # type: ignore
    finally:
        sys.path.pop(0)
    chats = bot.read_user_chats()
    chat = chats.get(jenkins_user)
    if not chat:
        raise RuntimeError(
            f"{jenkins_user!r} has no linked private chat; send /link {jenkins_user} to the bot"
        )
    return str(chat)


def _sender():
    spec = importlib.util.spec_from_file_location(
        "tg_send", ROOT / "jenkins" / "telegram_send.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def notify_personal(
    text: str,
    *,
    jenkins_user: str = "harman",
    document: Path | None = None,
) -> bool:
    """Deliver ``text`` (HTML) to the user's private chat. Returns True on success."""
    os.environ["TG_TOKEN"] = _token()
    chat = _personal_chat(jenkins_user)
    tg = _sender()
    if document is not None and Path(document).exists():
        status, _ = tg.send_document(chat, Path(document), text)
    else:
        status, _ = tg.post(
            "sendMessage",
            {
                "chat_id": chat,
                "parse_mode": "HTML",
                "disable_web_page_preview": "true",
                "text": text[:4000],
            },
        )
    return status == 200
