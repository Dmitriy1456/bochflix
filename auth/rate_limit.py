"""Ограничители частоты запросов и защиты от перебора (в памяти, с ограниченным размером)."""

from __future__ import annotations

import ipaddress
import threading
import time
from collections import OrderedDict, deque
from typing import Deque, Optional, Tuple

from fastapi import HTTPException, Request, status

from .config import AuthSettings

MAX_TRACKED_KEYS = 10_000


def _is_valid_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def get_client_ip(request: Request, settings: AuthSettings) -> str:
    """Извлекает реальный IP клиента. Доверяет X-Real-IP / X-Forwarded-For только от TRUSTED_PROXY_IPS."""
    direct_ip = request.client.host if (request.client and request.client.host) else "127.0.0.1"
    if direct_ip not in settings.TRUSTED_PROXY_IPS:
        return direct_ip

    x_real_ip = request.headers.get("x-real-ip", "").strip()
    if x_real_ip and _is_valid_ip(x_real_ip):
        return x_real_ip

    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        for candidate in reversed(parts):
            if _is_valid_ip(candidate) and candidate not in settings.TRUSTED_PROXY_IPS:
                return candidate
        if parts and _is_valid_ip(parts[0]):
            return parts[0]

    return direct_ip


def _prune_ordered_dict(store: OrderedDict, max_size: int) -> None:
    while len(store) > max_size:
        store.popitem(last=False)


class _SlidingWindowStore:
    """Потокобезопасное LRU-хранилище скользящих окон с ограничением памяти."""

    def __init__(self, max_keys: int = MAX_TRACKED_KEYS) -> None:
        self._lock = threading.Lock()
        self._max_keys = max_keys
        self._windows: OrderedDict[str, Deque[float]] = OrderedDict()
        self._blocked_until: OrderedDict[str, float] = OrderedDict()

    def clear(self) -> None:
        with self._lock:
            self._windows.clear()
            self._blocked_until.clear()

    def check_cooldown(self, key: str, now: Optional[float] = None) -> int:
        ts = now if now is not None else time.monotonic()
        with self._lock:
            until = self._blocked_until.get(key)
            if until is None:
                return 0
            if ts >= until:
                self._blocked_until.pop(key, None)
                return 0
            self._blocked_until.move_to_end(key)
            return max(1, int(until - ts + 0.999))

    def record_event(
        self,
        key: str,
        window_sec: int,
        cooldown_fn=None,
        now: Optional[float] = None,
    ) -> int:
        ts = now if now is not None else time.monotonic()
        cutoff = ts - window_sec
        with self._lock:
            dq = self._windows.get(key)
            if dq is None:
                dq = deque()
                self._windows[key] = dq
            else:
                self._windows.move_to_end(key)

            while dq and dq[0] <= cutoff:
                dq.popleft()
            dq.append(ts)
            count = len(dq)

            cooldown = cooldown_fn(count) if cooldown_fn else 0
            if cooldown > 0:
                self._blocked_until[key] = max(self._blocked_until.get(key, 0.0), ts + cooldown)
                self._blocked_until.move_to_end(key)
                _prune_ordered_dict(self._blocked_until, self._max_keys)

            _prune_ordered_dict(self._windows, self._max_keys)
            return count

    def clear_key(self, key: str) -> None:
        with self._lock:
            self._windows.pop(key, None)
            self._blocked_until.pop(key, None)

    def check_and_consume(
        self,
        key: str,
        window_sec: int,
        limit: int,
        now: Optional[float] = None,
    ) -> Tuple[bool, int]:
        ts = now if now is not None else time.monotonic()
        cutoff = ts - window_sec
        with self._lock:
            dq = self._windows.get(key)
            if dq is None:
                dq = deque()
                self._windows[key] = dq
            else:
                self._windows.move_to_end(key)

            while dq and dq[0] <= cutoff:
                dq.popleft()

            if len(dq) >= limit:
                retry_after = max(1, int((dq[0] + window_sec) - ts + 0.999))
                _prune_ordered_dict(self._windows, self._max_keys)
                return False, retry_after

            dq.append(ts)
            _prune_ordered_dict(self._windows, self._max_keys)
            return True, 0


_login_pair_store = _SlidingWindowStore()
_login_ip_store = _SlidingWindowStore()
_login_user_store = _SlidingWindowStore()
_reg_minute_store = _SlidingWindowStore()
_reg_daily_store = _SlidingWindowStore()
_refresh_invalid_store = _SlidingWindowStore()
_admin_elevate_ip_store = _SlidingWindowStore()


def reset_rate_limiters() -> None:
    """Сбрасывает состояние всех ограничителей (используется в тестах)."""
    for store in (
        _login_pair_store,
        _login_ip_store,
        _login_user_store,
        _reg_minute_store,
        _reg_daily_store,
        _refresh_invalid_store,
        _admin_elevate_ip_store,
    ):
        store.clear()


def _raise_rate_limited(retry_after: int, message: str = "Too many attempts, please try again later") -> None:
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail={"code": "rate_limited", "message": message},
        headers={"Retry-After": str(max(1, retry_after))},
    )


def check_login_allowed(ip: str, username: str, settings: AuthSettings) -> None:
    """Проверяет прогрессивную задержку по (IP, логин), лимит по IP и мягкое замедление по логину."""
    now = time.monotonic()
    norm_user = username.strip().lower()
    pair_key = f"{ip}|{norm_user}"

    retry_pair = _login_pair_store.check_cooldown(pair_key, now=now)
    retry_ip = _login_ip_store.check_cooldown(ip, now=now)
    retry_user = _login_user_store.check_cooldown(norm_user, now=now)
    retry = max(retry_pair, retry_ip, retry_user)
    if retry > 0:
        _raise_rate_limited(retry)


def record_login_failure(ip: str, username: str, settings: AuthSettings) -> None:
    """Фиксирует неудачную попытку входа и выставляет прогрессивную паузу без вечной блокировки."""
    now = time.monotonic()
    norm_user = username.strip().lower()
    pair_key = f"{ip}|{norm_user}"
    win = settings.LOGIN_FAIL_WINDOW_SEC

    _login_pair_store.record_event(
        pair_key,
        win,
        cooldown_fn=lambda cnt: (
            min(60, 2 ** min(6, cnt - settings.LOGIN_FAIL_PAIR_SOFT_THRESHOLD))
            if cnt >= settings.LOGIN_FAIL_PAIR_SOFT_THRESHOLD
            else 0
        ),
        now=now,
    )
    _login_ip_store.record_event(
        ip,
        win,
        cooldown_fn=lambda cnt: (
            min(60, 2 ** min(6, cnt - settings.LOGIN_FAIL_IP_LIMIT))
            if cnt >= settings.LOGIN_FAIL_IP_LIMIT
            else 0
        ),
        now=now,
    )
    # Распределённый перебор на один логин: короткая пауза (3с), не вечная блокировка аккаунта
    _login_user_store.record_event(
        norm_user,
        win,
        cooldown_fn=lambda cnt: 3 if cnt >= settings.LOGIN_FAIL_USER_COOLDOWN_THRESHOLD else 0,
        now=now,
    )


def record_login_success(ip: str, username: str) -> None:
    """Сбрасывает счётчик неудач для пары (IP, логин) после успешного входа."""
    norm_user = username.strip().lower()
    _login_pair_store.clear_key(f"{ip}|{norm_user}")


def check_and_consume_registration_quota(ip: str, settings: AuthSettings) -> None:
    """Ограничивает количество регистраций с одного IP за минуту и за сутки."""
    now = time.monotonic()
    ok_min, retry_min = _reg_minute_store.check_and_consume(
        ip, 60, settings.REG_IP_PER_MINUTE_LIMIT, now=now
    )
    if not ok_min:
        _raise_rate_limited(retry_min, "Too many registration attempts")

    ok_day, retry_day = _reg_daily_store.check_and_consume(
        ip, 86400, settings.REG_IP_DAILY_LIMIT, now=now
    )
    if not ok_day:
        _raise_rate_limited(retry_day, "Daily registration limit exceeded for this IP")


def check_refresh_invalid_allowed(ip: str, settings: AuthSettings) -> None:
    """Блокирует поток невалидных POST /auth/refresh с одного IP до обращения к БД."""
    retry = _refresh_invalid_store.check_cooldown(ip)
    if retry > 0:
        _raise_rate_limited(retry)


def record_refresh_invalid(ip: str, settings: AuthSettings) -> None:
    """Фиксирует неудачный /auth/refresh (отсутствующий/отозванный токен) для IP."""
    _refresh_invalid_store.record_event(
        ip,
        60,
        cooldown_fn=lambda cnt: (
            min(30, 2 ** min(5, cnt - settings.REFRESH_INVALID_IP_LIMIT))
            if cnt >= settings.REFRESH_INVALID_IP_LIMIT
            else 0
        ),
    )


def check_admin_elevate_rate_limit(request: Request, settings: AuthSettings) -> None:
    """Ограничивает число запросов POST /admin/auth/elevate с одного IP в минуту."""
    ip = get_client_ip(request, settings)
    ok, retry_after = _admin_elevate_ip_store.check_and_consume(
        ip, 60, settings.ADMIN_ELEVATE_IP_LIMIT
    )
    if not ok:
        _raise_rate_limited(retry_after, "Too many admin authentication attempts")
