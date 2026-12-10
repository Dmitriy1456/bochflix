"""Pydantic-схемы модуля шортов и баллов фильма."""

from __future__ import annotations

from typing import List, Optional
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator


class ShortCardResponse(BaseModel):
    """Карточка шорта в ленте, детальном просмотре и после создания."""

    shorts_id: int
    movie_id: int
    movie_pnr: Optional[str] = None
    movie_title: str
    movie_poster_url: Optional[str] = None
    movie_description: Optional[str] = None
    description: str = ""
    video_url: str
    created_at: str
    likes: int = Field(default=0, ge=0)
    dislikes: int = Field(default=0, ge=0)
    movie_points: int = 0
    my_reaction: int = 0
    is_saved: bool = False


class SavedShortCardResponse(ShortCardResponse):
    """Карточка сохранённого шорта с датой добавления."""

    added_at: str


class HistoryShortCardResponse(ShortCardResponse):
    """Карточка просмотренного шорта с датой последнего просмотра."""

    watched_at: str


class ShortsFeedResponse(BaseModel):
    """Ответ ленты шортов с курсорной пагинацией и seed."""

    items: List[ShortCardResponse] = Field(default_factory=list)
    next_cursor: Optional[int] = None
    has_more: bool
    seed: int = Field(..., ge=0)


class ShortReactionRequest(BaseModel):
    """Тело запроса на установку реакции (строго 1 или -1, без bool/float/str)."""

    model_config = ConfigDict(extra="forbid")

    reaction: StrictInt = Field(..., description="1 (лайк) или -1 (дизлайк)")

    @field_validator("reaction")
    @classmethod
    def _validate_reaction(cls, value: int) -> int:
        if isinstance(value, bool) or value not in (1, -1):
            raise ValueError("reaction must be 1 or -1")
        return value


class ShortReactionResponse(BaseModel):
    """Ответ после установки или снятия реакции на шорт."""

    my_reaction: int
    likes: int = Field(..., ge=0)
    dislikes: int = Field(..., ge=0)
    movie_id: int
    movie_points: int
    my_contribution: int
    points_delta: int


class ShortSaveResponse(BaseModel):
    """Ответ добавления/удаления шорта в сохранённые."""

    shorts_id: int
    is_saved: bool


class SavedShortsPaginatedResponse(BaseModel):
    """Пагинированный список сохранённых шортов пользователя."""

    items: List[SavedShortCardResponse] = Field(default_factory=list)
    limit: int
    offset: int
    has_more: bool


class ShortsHistoryPaginatedResponse(BaseModel):
    """Пагинированный список истории просмотренных шортов пользователя."""

    items: List[HistoryShortCardResponse] = Field(default_factory=list)
    limit: int
    offset: int
    has_more: bool


class ShortHistoryRecordResponse(BaseModel):
    """Ответ после записи просмотра шорта в историю."""

    shorts_id: int
    watched_at: str


class ShortHistoryDeleteResponse(BaseModel):
    """Ответ после удаления записи или очистки истории шортов."""

    deleted: bool = True
    removed: int = 0


class ShortShareResponse(BaseModel):
    """Ответ генерации ссылки на шорт."""

    url: str


class MoviePointsResponse(BaseModel):
    """Текущий счёт фильма по реакциям на его шорты (может быть отрицательным)."""

    movie_id: int
    points: int


class AdminShortCreateRequest(BaseModel):
    """Запрос администратора на регистрацию существующего файла шорта."""

    model_config = ConfigDict(extra="forbid")

    movie_id: StrictInt = Field(..., ge=1)
    shorts_path: StrictStr = Field(..., min_length=1, max_length=500)
    description: str = Field(default="", max_length=500)


class AdminShortDeleteResponse(BaseModel):
    """Отчёт администратора об удалении шорта и очистке связанных данных."""

    deleted: bool = True
    shorts_id: int
    movie_id: int
    removed_reactions: int = 0
    removed_saved: int = 0
    removed_contributions: int = 0
    points_subtracted: int = 0
