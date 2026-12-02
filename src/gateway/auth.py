import hashlib
import secrets

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from .errors import GatewayError
from .models import ApiKey

KEY_PREFIX = "gw-"


def generate_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode()).hexdigest()


async def create_api_key(sessionmaker: async_sessionmaker, name: str) -> str:
    """Create a key and return the raw value. It is shown once and never stored."""
    raw = generate_key()
    async with sessionmaker() as session:
        session.add(ApiKey(name=name, key_hash=hash_key(raw), key_prefix=raw[:10]))
        await session.commit()
    return raw


def _extract_key(request: Request) -> str | None:
    # Accept both the Anthropic SDK header and a standard bearer token.
    if key := request.headers.get("x-api-key"):
        return key
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


async def authenticate(request: Request) -> ApiKey:
    raw = _extract_key(request)
    if not raw:
        raise GatewayError(401, "authentication_error", "Missing gateway API key")
    async with request.app.state.sessionmaker() as session:
        key = await session.scalar(
            select(ApiKey).where(ApiKey.key_hash == hash_key(raw), ApiKey.revoked_at.is_(None))
        )
    if key is None:
        raise GatewayError(401, "authentication_error", "Invalid gateway API key")
    return key
