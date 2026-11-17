"""Top-level API router."""

from fastapi import APIRouter

from .github import router as github_router
from .health import router as health_router

router = APIRouter()
router.include_router(health_router)
router.include_router(github_router)
