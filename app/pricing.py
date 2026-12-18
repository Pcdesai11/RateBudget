from app.config import GatewayConfig, Price


def cost_usd(price: Price, prompt_tokens: int, completion_tokens: int) -> float:
    return (prompt_tokens * price.prompt + completion_tokens * price.completion) / 1_000_000


def estimate_request_cost(
    config: GatewayConfig,
    provider: str,
    model: str,
    prompt_tokens: int,
    max_completion_tokens: int,
) -> float:
    price = config.price_for(provider, model)
    return cost_usd(price, prompt_tokens, max_completion_tokens)
