"""FastAPI sub-application for Telegram Mini App REST API."""

from __future__ import annotations

import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from starlette.datastructures import MutableHeaders

from src.api import (
    portal,
    routes_analytics,
    routes_auth,
    routes_chats,
    routes_clients,
    routes_gallery,
    routes_health,
    routes_measurements,
    routes_orders,
    routes_photo,
    routes_pricing,
    routes_settings,
    routes_whatsapp,
)
from src.config import settings
from src.db import postgres
from src.utils.metrics import render_metrics


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not hasattr(app.state, "pg_pool"):
        app.state.pg_pool = await postgres.create_pool(settings)
        app.state.owns_pool = True
        await postgres.run_migrations(app.state.pg_pool)
        await postgres.seed_default_materials(app.state.pg_pool)
        await postgres.seed_default_prices(app.state.pg_pool)
    else:
        app.state.owns_pool = False
    if settings.waha_url:
        from src.db.redis_client import RedisClient

        redis = RedisClient(settings.redis_url)
        await redis.connect()
        app.state.redis_client = redis
        for phone in settings.manager_whatsapp_numbers_list:
            await app.state.pg_pool.execute(
                "INSERT INTO managers(phone_e164) VALUES($1) ON CONFLICT DO NOTHING", phone
            )
    yield
    redis_client = getattr(app.state, "redis_client", None)
    if redis_client is not None:
        await redis_client.close()
    if getattr(app.state, "owns_pool", False):
        await postgres.close_pool(app.state.pg_pool)


class Cabinet(StaticFiles):
    """The pages of the cabinet. A phone must ask for the page itself every time, or it opens an old one after an update."""

    def file_response(self, full_path, *args, **kwargs):
        response = super().file_response(full_path, *args, **kwargs)
        if str(full_path).endswith(".html"):
            response.headers["Cache-Control"] = "no-cache"
        return response


def cabinet_build(dist: Path) -> str:
    """The name of the built script. The open page knows its own and compares."""
    page = dist / "index.html"
    found = re.search(r'src="/assets/([^"/]+\.js)"', page.read_text(encoding="utf-8")) if page.is_file() else None
    return found[1] if found else ""


class BuildHeader:
    """Names the build in the answers, so that a page left open since the last update reloads itself."""

    def __init__(self, app, build: str):
        self.app, self.build = app, build

    async def __call__(self, scope, receive, send):
        async def named(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Cabinet-Build"] = self.build
            await send(message)

        await self.app(scope, receive, named if self.build and scope["type"] == "http" else send)


def create_app() -> FastAPI:
    app = FastAPI(title="Shermos Mini App API", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "X-Telegram-Init-Data",
            "X-CMS-Admin-Token",
            "X-CSRF-Token",
            "Content-Type",
        ],
    )
    dist = Path("mini-app/dist")
    app.add_middleware(BuildHeader, build=cabinet_build(dist))
    app.include_router(portal.router)
    app.include_router(routes_auth.router)
    app.include_router(routes_orders.router)
    app.include_router(routes_clients.router)
    app.include_router(routes_measurements.router)
    app.include_router(routes_chats.router)
    app.include_router(routes_pricing.router)
    app.include_router(routes_gallery.router)
    app.include_router(routes_analytics.router)
    app.include_router(routes_settings.router)
    app.include_router(routes_whatsapp.router)
    app.include_router(routes_health.router)
    app.include_router(routes_photo.router)

    @app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
    async def moved(path: str):
        """Only a page older than the server asks for what is not here. Without this it blames the internet."""
        raise HTTPException(404, "Кабинет обновился. Обновите страницу.")

    @app.get("/health")
    async def health():
        return {"ok": True, "service": "shermos-mini-api"}

    @app.get("/metrics", include_in_schema=False)
    async def metrics():
        body, content_type = render_metrics()
        return Response(content=body, media_type=content_type)

    if settings.waha_url and (dist / "index.html").is_file():
        app.mount("/", Cabinet(directory=dist, html=True))
    return app


app = create_app()
