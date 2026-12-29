"""Messages through a Telegram bot that the person makes for themselves with @BotFather.

The token stays in the local database. It is never printed or logged: whoever has it can write
as the bot.
"""

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from html import escape
from typing import Any

import httpx

from tour_parser.store import News, Store, Watch
from tour_parser.wording import news_hotel, news_rest, watch_title

API = "https://api.telegram.org"
TOKEN, CHAT, PROBLEM = "telegram_token", "telegram_chat", "telegram_problem"
# Telegram cuts nothing: a longer message is refused.
LIMIT = 4096
SHOWN = 10
_MORE = len("и ещё 10000, все варианты на странице поиска в программе") + 1
GREETING = "Сюда будут приходить новости о ценах на туры, за которыми вы следите в Tour Parser."

_TOKEN = re.compile(r"\d{5,15}:[A-Za-z0-9_-]{30,60}")
_CHAT = re.compile(r"-?\d{1,20}")


class _HideToken(logging.Filter):
    """httpx logs every address it asks, and the address of the bot API holds the token."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if "/bot" in message:
            record.msg, record.args = re.sub(r"/bot[^/\s]+", "/bot…", message), None
        return True


logging.getLogger("httpx").addFilter(_HideToken())


class Failed(Exception):
    """Telegram did not take the message."""


@dataclass(frozen=True, slots=True)
class Chat:
    token: str = field(repr=False)
    id: str

    @property
    def bot(self) -> str:
        """The number of the bot, the part of the token that is not secret."""
        return self.token.partition(":")[0]


def stored(store: Store) -> Chat | None:
    token, chat = store.setting(TOKEN), store.setting(CHAT)
    return Chat(token, chat) if token and chat else None


async def connect(store: Store, http: httpx.AsyncClient, token: str, chat_id: str) -> Chat:
    """Checks the bot with a first message and keeps it. Finds the chat if none is given."""
    token, chat_id = token.strip(), "".join(chat_id.split())
    if not _TOKEN.fullmatch(token):
        raise Failed(
            "Это не похоже на токен. Он выглядит как 123456789:AAH… — скопируйте его целиком."
        )
    if chat_id and not _CHAT.fullmatch(chat_id):
        raise Failed("Номер чата — это число, например 123456789.")
    chat = Chat(token, chat_id or await _find_chat(http, token))
    await send(http, chat, GREETING)
    with store.transaction():
        store.put_settings({TOKEN: chat.token, CHAT: chat.id})
        store.drop_settings(PROBLEM)
        # The news found before are on the page; the chat gets what is found from now on.
        store.mark_all_sent()
    return chat


def disconnect(store: Store) -> None:
    store.drop_settings(TOKEN, CHAT, PROBLEM)


async def send(http: httpx.AsyncClient, chat: Chat, text: str) -> None:
    await _call(
        http,
        chat.token,
        "sendMessage",
        {
            "chat_id": chat.id,
            "text": text,
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
        },
    )


def message(watches: Iterable[Watch], news: list[News]) -> str:
    """All the news in one message, by watch and cheapest first, as much as Telegram takes.

    Telegram counts the visible text only, so a long link costs nothing.
    """
    parts: list[str] = []
    room = LIMIT
    latest = _latest(news)
    for watch in watches:
        found = sorted((item for item in latest if item.watch_id == watch.id), key=_price)
        title = watch_title(watch)
        if not found or len(title) + 2 + _MORE > room:
            continue
        room -= len(title) + 2
        lines = [f"<b>{escape(title)}</b>"]
        for shown, item in enumerate(found):
            visible = f"• {news_hotel(item)}{news_rest(item)}"
            # Room is kept for the line that says how many are left out.
            if shown == SHOWN or len(visible) + 1 + _MORE > room:
                more = f"и ещё {len(found) - shown}, все варианты на странице поиска в программе"
                lines.append(more)
                room -= len(more) + 1
                break
            room -= len(visible) + 1
            lines.append(
                f'• <a href="{escape(item.url)}">{escape(news_hotel(item))}</a>'
                f"{escape(news_rest(item))}"
            )
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def _latest(news: list[News]) -> list[News]:
    """One line per stay: a message that did not go is told as one change with the next one."""
    merged: dict[tuple[int, str], News] = {}
    for item in news:
        first = merged.get((item.watch_id, item.item))
        merged[item.watch_id, item.item] = replace(item, told=first.told) if first else item
    return list(merged.values())


def _price(news: News) -> int:
    return news.price


async def _find_chat(http: httpx.AsyncClient, token: str) -> str:
    """The chat of the last person who wrote to the bot: of a new bot, its owner."""
    updates = await _call(http, token, "getUpdates", {"allowed_updates": ["message"]})
    chats = [
        update["message"]["chat"]
        for update in updates or ()
        if isinstance(update, dict) and isinstance(update.get("message"), dict)
    ]
    private = [chat["id"] for chat in chats if chat.get("type") == "private" and "id" in chat]
    if not private:
        raise Failed(
            "Бот ещё не получил от вас сообщений. "
            "Откройте его в Telegram, нажмите «Запустить» и попробуйте снова."
        )
    return str(private[-1])


async def _call(
    http: httpx.AsyncClient, token: str, method: str, payload: dict[str, object]
) -> Any:
    try:
        response = await http.post(f"{API}/bot{token}/{method}", json=payload)
    except httpx.HTTPError:
        # Not chained: the error of httpx names the address, and the address holds the token.
        raise Failed("Telegram не отвечает. Проверьте интернет и попробуйте позже.") from None
    try:
        answer = response.json()
    except ValueError:
        answer = {}
    if isinstance(answer, dict) and answer.get("ok"):
        return answer.get("result")
    raise Failed(
        _problem(
            response.status_code, answer.get("description") if isinstance(answer, dict) else None
        )
    )


def _problem(status: int, description: object) -> str:
    if status == 401:
        return "Telegram не узнал токен. Скопируйте его у @BotFather ещё раз."
    if status == 403:
        return "Бот не может писать в этот чат. Откройте бота в Telegram и нажмите «Запустить»."
    if status == 400 and "chat not found" in str(description):
        return (
            "Такого чата нет. Откройте бота в Telegram, нажмите «Запустить» "
            "и оставьте номер чата пустым."
        )
    return f"Telegram ответил: {description or f'HTTP {status}'}"
