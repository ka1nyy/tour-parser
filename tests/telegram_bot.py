"""An invented Telegram Bot API: it answers as the real one does and keeps what it was sent."""

import json
from dataclasses import dataclass, field
from typing import Any

import httpx

HOST = "api.telegram.org"
TOKEN = "123456789:AAH" + "x" * 30
CHAT = 4242


@dataclass
class Bot:
    # What people have written to the bot, as getUpdates returns it.
    updates: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {"update_id": 1, "message": {"chat": {"id": CHAT, "type": "private"}, "text": "/start"}}
        ]
    )
    status: int = 200
    sent: list[dict[str, Any]] = field(default_factory=list)

    def answer(self, request: httpx.Request) -> httpx.Response:
        _, bot, method = request.url.path.split("/")
        if bot != f"bot{TOKEN}":
            return _failure(401, "Unauthorized")
        if self.status != 200:
            return _failure(self.status, "Too Many Requests: retry after 30")
        asked = json.loads(request.content)
        if method == "getUpdates":
            return httpx.Response(200, json={"ok": True, "result": self.updates})
        if str(asked["chat_id"]) != str(CHAT):
            return _failure(400, "Bad Request: chat not found")
        self.sent.append(asked)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(self.sent)}})

    @property
    def texts(self) -> list[str]:
        return [message["text"] for message in self.sent]


def _failure(status: int, description: str) -> httpx.Response:
    return httpx.Response(
        status, json={"ok": False, "error_code": status, "description": description}
    )
