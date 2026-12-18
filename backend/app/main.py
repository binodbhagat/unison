from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api import auth, channel_config, contacts, conversations, health, ops, voice, webchat, webhooks, ws
from app.config import get_settings
from app.db.seed import seed_default_workspace
from app.db.session import get_session_factory, init_db
from app.services.event_bus import event_bus

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await init_db()
    await event_bus.start()
    factory = get_session_factory()
    async with factory() as db:
        await seed_default_workspace(db)
    yield
    await event_bus.stop()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(webhooks.router)
    app.include_router(webchat.router)
    app.include_router(conversations.router)
    app.include_router(contacts.router)
    app.include_router(voice.router)
    app.include_router(channel_config.router)
    app.include_router(ops.router)
    app.include_router(ws.router)

    if FRONTEND_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

        @app.get("/", include_in_schema=False)
        async def serve_inbox():
            index_file = FRONTEND_DIR / "index.html"
            if index_file.exists():
                return FileResponse(str(index_file))
            return {"app": settings.app_name, "docs": "/docs"}

        @app.get("/widget-demo", include_in_schema=False)
        async def serve_widget_demo():
            demo_file = FRONTEND_DIR / "widget-demo.html"
            if demo_file.exists():
                return FileResponse(str(demo_file))
            return {"app": settings.app_name, "widget": "/static/widget/socify-widget.js"}

    return app


app = create_app()
