"""Small protocols shared by analysis workflows and model adapters."""

from __future__ import annotations

from typing import Any, Protocol


class ChatJsonClient(Protocol):
    """The minimum model interface required by the application."""

    def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        ...
