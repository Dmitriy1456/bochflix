"""Pydantic-схемы модуля user_data."""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator


class ProgressUpdateRequest(BaseModel):
    """Запрос сохранения прогресса просмотра (строго целые числа, без timestamp от клиента)."""

    model_config = ConfigDict(extra="forbid")

    movie_id: StrictInt = Field(..., ge=1, description="Целочисленный ID фильма")
    position: StrictInt = Field(..., ge=0, description="Позиция воспроизведения в секундах")
    season: Optional[StrictInt] = Field(default=None, ge=1, description="Номер сезона (для сериалов)")
    episode: Optional[StrictInt] = Field(default=None, ge=1, description="Номер серии (для сериалов)")

    @model_validator(mode="after")
    def _validate_episode_pair(self) -> "ProgressUpdateRequest":
        if (self.season is None) != (self.episode is None):
            raise ValueError("Both season and episode must be provided together")
        return self


class EpisodeProgressItem(BaseModel):
    """Сохранённый прогресс конкретной серии сериала."""

    season: int = Field(..., ge=1)
    episode: int = Field(..., ge=1)
    position: int = Field(..., ge=0)
    finished: bool
    updated_at: Optional[str] = None


class ProgressResponse(BaseModel):
    """Ответ прогресса просмотра фильма или сериала."""

    position: int = Field(..., ge=0)
    finished: bool
    updated_at: Optional[str] = None
    season: Optional[int] = None
    episode: Optional[int] = None
    episodes: Optional[List[EpisodeProgressItem]] = None


class IdsResponse(BaseModel):
    """Список ID фильмов пользователя (для инициализации состояния кнопок)."""

    ids: List[int] = Field(default_factory=list)


class ListActionResponse(BaseModel):
    """Ответ добавления/удаления элемента в список."""

    movie_id: int
    active: bool


class DeleteResponse(BaseModel):
    """Ответ удаления одной записи или очистки истории."""

    deleted: bool = True
    deleted_count: int = 0


class PaginatedMoviesResponse(BaseModel):
    """Пагинированный список карточек фильмов (избранное, смотреть позже, история)."""

    items: List[Dict[str, Any]] = Field(default_factory=list)
    limit: int
    offset: int
    has_more: bool


class ImportRequest(BaseModel):
    """Пакетный одноразовый импорт локальных данных пользователя."""

    model_config = ConfigDict(extra="forbid")

    favorites: List[Any] = Field(default_factory=list, max_length=500)
    watch_later: List[Any] = Field(default_factory=list, max_length=500)
    history: List[Any] = Field(default_factory=list, max_length=200)


class ImportCategoryStats(BaseModel):
    """Статистика импорта по одному разделу."""

    accepted: int = 0
    skipped: int = 0


class ImportResponse(BaseModel):
    """Итоговый отчёт одноразовый импорта."""

    accepted: int = 0
    skipped: int = 0
    details: Dict[str, ImportCategoryStats] = Field(default_factory=dict)


class ShareStatusResponse(BaseModel):
    """Статус публичного доступа по ссылке к разделу «Избранное»."""

    enabled: bool
    token: Optional[str] = None
    share_url: Optional[str] = None
