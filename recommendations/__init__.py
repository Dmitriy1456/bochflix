"""
Модуль рекомендательной системы Bochflix (изолированный корневой пакет `recommendations/`).
Подключение — одна строка в `backend/main.py`: `setup_recommendations(app)`.
Ядро (`service`, `pipeline`, `repository`, `users_sync`, `hooks`) не импортирует FastAPI.
"""

from .integration import setup_recommendations
from .service import RecommendationService, configure_service, get_service

__all__ = [
    "RecommendationService",
    "configure_service",
    "get_service",
    "setup_recommendations",
]
