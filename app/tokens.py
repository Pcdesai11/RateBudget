from __future__ import annotations

from typing import Any


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def messages_text(messages: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for message in messages:
        content = message.get("content", "")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    parts.append(str(item.get("text", "")))
                elif isinstance(item, str):
                    parts.append(item)
        role = message.get("role")
        if role:
            parts.append(str(role))
    return "\n".join(parts)


def estimate_prompt_tokens(messages: list[dict[str, Any]]) -> int:
    return max(1, estimate_tokens(messages_text(messages)) + 4 * len(messages))
