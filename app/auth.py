from fastapi import Header, HTTPException, Request, status

from app.config import GatewayConfig, TeamConfig


def extract_bearer(authorization: str | None) -> str:
    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Authorization header",
        )
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authorization must be a Bearer token",
        )
    return token.strip()


def resolve_team(config: GatewayConfig, api_key: str) -> TeamConfig:
    team = config.team_by_key(api_key)
    if team is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unknown API key",
        )
    return team


def require_admin(request: Request, x_admin_key: str | None = Header(default=None)) -> None:
    expected = request.app.state.settings.admin_key
    provided = x_admin_key
    if not provided:
        auth = request.headers.get("authorization")
        if auth:
            provided = extract_bearer(auth)
    if provided != expected:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Admin authentication required",
        )
