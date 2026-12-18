from __future__ import annotations

from app.providers.anthropic import AnthropicProvider
from app.providers.base import Provider
from app.providers.mock import MockProvider
from app.providers.openai_compat import OpenAICompatProvider
from app.settings import Settings


class ProviderRegistry:
    def __init__(self, providers: dict[str, Provider]) -> None:
        self.providers = providers

    def get(self, name: str) -> Provider:
        if name not in self.providers:
            raise KeyError(f"Unknown provider: {name}")
        return self.providers[name]

    async def health(self) -> dict[str, bool]:
        result: dict[str, bool] = {}
        for name, provider in self.providers.items():
            result[name] = await provider.health()
        return result

    async def aclose(self) -> None:
        for provider in self.providers.values():
            await provider.aclose()


def build_registry(settings: Settings) -> ProviderRegistry:
    providers: dict[str, Provider] = {}

    if settings.openai_api_key:
        providers["openai"] = OpenAICompatProvider(
            "openai", settings.openai_base_url, settings.openai_api_key
        )
    elif settings.mock_providers:
        providers["openai"] = MockProvider("openai")

    if settings.anthropic_api_key:
        providers["anthropic"] = AnthropicProvider(
            settings.anthropic_base_url, settings.anthropic_api_key
        )
    elif settings.mock_providers:
        providers["anthropic"] = MockProvider("anthropic")

    # Prefer a live Ollama daemon. Fall back to the mock when the demo flag is on
    # and no cloud keys were supplied, so the stack still answers locally.
    if settings.mock_providers and not settings.openai_api_key:
        providers["ollama"] = MockProvider("ollama", latency_ms=20)
    else:
        providers["ollama"] = OpenAICompatProvider(
            "ollama",
            settings.ollama_base_url.rstrip("/") + "/v1",
        )

    return ProviderRegistry(providers)
