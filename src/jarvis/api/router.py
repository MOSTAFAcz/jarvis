"""Top-level API router."""

from fastapi import APIRouter

from .admin import router as admin_router
from .github import router as github_router
from .health import router as health_router
from .infra_admin import router as infra_admin_router
from .web_admin import router as web_admin_router

router = APIRouter()
router.include_router(health_router)
router.include_router(github_router)
router.include_router(admin_router)
router.include_router(web_admin_router)
router.include_router(infra_admin_router)
