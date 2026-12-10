"""Top-level API router aggregating all route modules."""

from fastapi import APIRouter

from app.api.routes.agent import router as agent_router
from app.api.routes.auth import router as auth_router
from app.api.routes.chat import router as chat_router
from app.api.routes.health import router as health_router
from app.api.routes.notices import router as notices_router
from app.api.routes.officer import router as officer_router
from app.api.routes.opportunities import router as opportunities_router

api_router = APIRouter()
api_router.include_router(health_router)
api_router.include_router(auth_router)
api_router.include_router(agent_router)
api_router.include_router(chat_router)
api_router.include_router(opportunities_router)
api_router.include_router(notices_router)
api_router.include_router(officer_router)
