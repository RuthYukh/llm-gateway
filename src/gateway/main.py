import logging
from contextlib import asynccontextmanager

import anthropic
from fastapi import FastAPI

from .config import Settings
from .db import init_db, make_engine, make_sessionmaker
from .errors import GatewayError, gateway_error_handler
from .proxy import router

logging.basicConfig(level=logging.INFO)


def make_upstream_client(settings: Settings) -> anthropic.AsyncAnthropic:
    kwargs = {"timeout": settings.upstream_timeout_s, "max_retries": settings.upstream_max_retries}
    if settings.anthropic_api_key:
        kwargs["api_key"] = settings.anthropic_api_key
    return anthropic.AsyncAnthropic(**kwargs)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = make_engine(settings.database_url)
        await init_db(engine)
        app.state.sessionmaker = make_sessionmaker(engine)
        app.state.upstream = make_upstream_client(settings)
        yield
        await app.state.upstream.close()
        await engine.dispose()

    app = FastAPI(title="LLM Gateway", version="0.1.0", lifespan=lifespan)
    app.add_exception_handler(GatewayError, gateway_error_handler)
    app.include_router(router)

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    return app


app = create_app()
