"""Schemas for service health endpoints."""

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    """Response payload returned by the GET /health endpoint."""

    status: str = Field(..., examples=["ok"])
    service: str = Field(..., examples=["PlacementPilot"])
    version: str = Field(..., examples=["0.1.0"])
    environment: str = Field(..., examples=["development"])
