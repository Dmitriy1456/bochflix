"""Типы событий взаимодействий и их веса (баллы, начисляемые жанрам контента)."""

from __future__ import annotations

from enum import Enum
from typing import Dict, FrozenSet, Optional

COMPLETION_THRESHOLD = 0.9  # прогресс >= 90 % — материал считается просмотренным


class EventType(str, Enum):
    # --- Сильные позитивные сигналы (учитываются в счётчике StrategySelector)
    FAVORITE_ADDED = "FAVORITE_ADDED"        # добавление в «Избранное»
    COMPLETED = "COMPLETED"                  # завершение просмотра >= 90 %
    SHORT_SAVED = "SHORT_SAVED"              # сохранение короткого видео (Кино-shorts)
    SHORT_LIKED = "SHORT_LIKED"              # лайк на короткое видео (Кино-shorts)
    WATCH_LATER_ADDED = "WATCH_LATER_ADDED"  # добавление в «Смотреть позже»
    ACTIVE_VIEW = "ACTIVE_VIEW"              # активный просмотр

    # --- Мягкие позитивные сигналы (этап C: корректируют жанровые баллы и тренды)
    TRAILER_VIEW = "TRAILER_VIEW"            # просмотр трейлера >= 10 сек
    SHORT_VIEW = "SHORT_VIEW"                # просмотр шортса >= 5 сек
    SHORT_SHARED = "SHORT_SHARED"            # шеринг шортса
    SHORT_CLICK = "SHORT_CLICK"              # переход к фильму из шортса
    DETAIL_VIEW = "DETAIL_VIEW"              # просмотр карточки фильма >= 5 сек
    BANNER_CLICK = "BANNER_CLICK"            # клик по кнопке в Hero Banner

    # --- Негативные / корректирующие сигналы (пол жанра всегда >= 0.0)
    EARLY_EXIT = "EARLY_EXIT"                # ранний отказ / выход в самом начале
    WATCH_LATER_REMOVED = "WATCH_LATER_REMOVED"  # удаление из «Смотреть позже»
    FAVORITE_REMOVED = "FAVORITE_REMOVED"    # удаление из «Избранного»
    SHORT_UNSAVED = "SHORT_UNSAVED"          # удаление шортса из сохранённых
    SHORT_UNLIKED = "SHORT_UNLIKED"          # снятие лайка с шортса (-1)
    SHORT_DISLIKED = "SHORT_DISLIKED"        # дизлайк на шортс (-2)
    SHORT_UNDISLIKED = "SHORT_UNDISLIKED"    # снятие дизлайка с шортса (+1, корректировка)


EVENT_WEIGHTS: Dict[str, float] = {
    EventType.FAVORITE_ADDED.value: 3.0,
    EventType.COMPLETED.value: 2.0,
    EventType.SHORT_SAVED.value: 2.0,
    EventType.SHORT_LIKED.value: 2.0,
    EventType.WATCH_LATER_ADDED.value: 2.0,
    EventType.ACTIVE_VIEW.value: 1.0,
    EventType.SHORT_UNDISLIKED.value: 1.0,
    EventType.TRAILER_VIEW.value: 0.5,
    EventType.SHORT_SHARED.value: 0.5,
    EventType.SHORT_CLICK.value: 0.5,
    EventType.SHORT_VIEW.value: 0.4,
    EventType.DETAIL_VIEW.value: 0.3,
    EventType.BANNER_CLICK.value: 0.2,
    EventType.EARLY_EXIT.value: -1.0,
    EventType.WATCH_LATER_REMOVED.value: -1.0,
    EventType.SHORT_UNSAVED.value: -1.0,
    EventType.SHORT_UNLIKED.value: -1.0,
    EventType.FAVORITE_REMOVED.value: -1.5,
    EventType.SHORT_DISLIKED.value: -2.0,
}

# Корректирующие события с положительным весом, которые НЕ считаются сильным позитивным действием для StrategySelector
NON_POSITIVE_ACTION_EVENTS: FrozenSet[str] = frozenset({
    EventType.SHORT_UNDISLIKED.value,
})

# События, разрешённые для строго анонимного агрегированного счётчика гостей (rec_guest_hits)
GUEST_ALLOWED_EVENTS: FrozenSet[EventType] = frozenset({
    EventType.TRAILER_VIEW,
    EventType.DETAIL_VIEW,
    EventType.BANNER_CLICK,
    EventType.SHORT_VIEW,
    EventType.SHORT_SHARED,
    EventType.SHORT_CLICK,
})


def normalize_event_type(
    event: str,
    progress_seconds: Optional[float] = None,
    duration_seconds: Optional[float] = None,
    completed: Optional[bool] = None,
) -> EventType:
    """
    Приводит входное событие к EventType.
    ACTIVE_VIEW с признаком completed=True или прогрессом >= 90 % повышается до COMPLETED
    (так клиенту достаточно слать один тип события при окончании просмотра).
    """
    try:
        etype = EventType(str(event).strip().upper())
    except ValueError as exc:
        allowed = ", ".join(e.value for e in EventType)
        raise ValueError(f"Неизвестный тип события {event!r}. Допустимы: {allowed}") from exc

    if etype is EventType.ACTIVE_VIEW:
        finished = bool(completed)
        if not finished and progress_seconds is not None and duration_seconds and duration_seconds > 0:
            finished = (progress_seconds / duration_seconds) >= COMPLETION_THRESHOLD
        if finished:
            return EventType.COMPLETED
    return etype


def normalize_guest_event_type(event: str) -> EventType:
    """Валидирует тип анонимного гостевого события (только мягкие сигналы интереса)."""
    try:
        etype = EventType(str(event).strip().upper())
    except ValueError as exc:
        allowed = ", ".join(sorted(e.value for e in GUEST_ALLOWED_EVENTS))
        raise ValueError(f"Недопустимое гостевое событие {event!r}. Допустимы: {allowed}") from exc
    if etype not in GUEST_ALLOWED_EVENTS:
        allowed = ", ".join(sorted(e.value for e in GUEST_ALLOWED_EVENTS))
        raise ValueError(f"Событие {etype.value!r} запрещено для анонимного счётчика. Допустимы: {allowed}")
    return etype
