from app.api.auto_apply import router as auto_apply_router
from app.api.daemon import router as daemon_router
from app.api.jobs import router as jobs_router
from app.api.profile import router as profile_router
from app.api.training import router as training_router

__all__ = [
    "auto_apply_router",
    "daemon_router",
    "jobs_router",
    "profile_router",
    "training_router",
]
