"""FastAPI application entry point and factory."""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.core.config import get_settings


def create_app() -> FastAPI:
    """Create and configure the PlacementPilot FastAPI application."""
    settings = get_settings()

    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="Agentic AI-powered campus placement operations platform.",
    )

    # Never allow wildcard origin '*' when allow_credentials=True
    safe_origins = [o for o in settings.cors_origins if o != "*"]
    application.add_middleware(
        CORSMiddleware,
        allow_origins=safe_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-CSRF-Token", "X-Request-ID"],
    )

    application.include_router(api_router)

    return application


app = create_app()
