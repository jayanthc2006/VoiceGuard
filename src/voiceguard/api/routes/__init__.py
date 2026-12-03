"""Router exports."""

from voiceguard.api.routes.events import router as events_router
from voiceguard.api.routes.health import router as health_router
from voiceguard.api.routes.metrics import router as metrics_router
from voiceguard.api.routes.policies import router as policies_router

__all__ = [
    "events_router",
    "health_router",
    "metrics_router",
    "policies_router",
]
