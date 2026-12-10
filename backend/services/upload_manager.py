"""Менеджер чанковой загрузки крупных медиафайлов во временное хранилище media/.staging/."""

from __future__ import annotations

import json
import math
import os
import re
import secrets
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from PIL import Image, UnidentifiedImageError

from backend.utils.video_meta import extract_video_metadata
from scripts.remux_to_monolithic import is_fragmented_mp4

from .media_pipeline import (
    ALLOWED_EXTENSIONS_BY_ROLE,
    MediaPipelineError,
    validate_svg_bytes,
)

MAX_CHUNK_BYTES = 16 * 1024 * 1024
DEFAULT_CHUNK_BYTES = 4 * 1024 * 1024
STAGING_TTL_SECONDS = 6 * 3600

ROLE_MAX_SIZE_BYTES: Dict[str, int] = {
    "video": 15 * 1024 * 1024 * 1024,
    "trailer": 2 * 1024 * 1024 * 1024,
    "short": 1 * 1024 * 1024 * 1024,
    "poster": 15 * 1024 * 1024,
    "desktop": 15 * 1024 * 1024,
    "mobile": 15 * 1024 * 1024,
    "logo": 15 * 1024 * 1024,
    "icon": 2 * 1024 * 1024,
}

_UPLOAD_ID_RE = re.compile(r"^upl_[a-f0-9]{24}$")
_staging_lock = threading.Lock()


def _staging_root(media_dir: Path) -> Path:
    root = Path(media_dir).resolve() / ".staging"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _validate_upload_id(upload_id: str) -> str:
    if not isinstance(upload_id, str) or not _UPLOAD_ID_RE.match(upload_id.strip()):
        raise MediaPipelineError(
            "ERR_INVALID_UPLOAD_ID",
            "upload",
            "Некорректный идентификатор загрузки.",
            status_code=400,
        )
    return upload_id.strip()


def _upload_dir(media_dir: Path, upload_id: str) -> Path:
    uid = _validate_upload_id(upload_id)
    root = _staging_root(media_dir)
    target = (root / uid).resolve()
    if not target.is_relative_to(root):
        raise MediaPipelineError("ERR_INVALID_UPLOAD_ID", "upload", "Недопустимый путь загрузки.", status_code=400)
    return target


def _read_meta(udir: Path) -> Dict[str, Any]:
    meta_path = udir / "meta.json"
    if not meta_path.is_file():
        raise MediaPipelineError(
            "ERR_UPLOAD_NOT_FOUND",
            "upload",
            "Сессия загрузки не найдена или устарела.",
            status_code=404,
        )
    return json.loads(meta_path.read_text(encoding="utf-8"))


def _write_meta(udir: Path, meta: Dict[str, Any]) -> None:
    meta_path = udir / "meta.json"
    tmp_path = udir / ".meta.json.tmp"
    tmp_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp_path, meta_path)


def cleanup_stale_uploads(media_dir: Path, ttl_seconds: int = STAGING_TTL_SECONDS) -> int:
    """Удаляет незавершённые загрузки старше TTL из media/.staging/."""
    root = Path(media_dir).resolve() / ".staging"
    if not root.is_dir():
        return 0
    now = time.time()
    removed = 0
    for child in root.iterdir():
        if not child.is_dir() or not _UPLOAD_ID_RE.match(child.name):
            continue
        meta_file = child / "meta.json"
        try:
            mtime = meta_file.stat().st_mtime if meta_file.is_file() else child.stat().st_mtime
            if now - mtime > ttl_seconds:
                shutil.rmtree(child, ignore_errors=True)
                removed += 1
        except OSError:
            pass
    return removed


def cleanup_upload(media_dir: Path, upload_id: str) -> None:
    """Удаляет временную папку конкретной загрузки."""
    try:
        udir = _upload_dir(media_dir, upload_id)
    except MediaPipelineError:
        return
    if udir.exists():
        shutil.rmtree(udir, ignore_errors=True)


def init_upload(
    media_dir: Path,
    *,
    role: str,
    filename: str,
    total_size: int,
    chunk_size: int = DEFAULT_CHUNK_BYTES,
    pnr: Optional[str] = None,
) -> Dict[str, Any]:
    """Инициализирует новую чанковую загрузку с проверкой расширения, лимита и свободного места."""
    clean_role = str(role or "").strip().lower()
    if clean_role not in ALLOWED_EXTENSIONS_BY_ROLE:
        raise MediaPipelineError(
            "ERR_INVALID_ROLE",
            "upload_init",
            f"Неизвестная роль файла: {clean_role}",
            status_code=400,
        )

    ext = Path(str(filename or "")).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS_BY_ROLE[clean_role]:
        allowed = ", ".join(sorted(ALLOWED_EXTENSIONS_BY_ROLE[clean_role]))
        raise MediaPipelineError(
            "ERR_UNSUPPORTED_FORMAT",
            "upload_init",
            f"Неподдерживаемый формат «{ext or 'без расширения'}» для '{clean_role}'. Разрешены: {allowed}.",
            status_code=415,
        )

    if total_size <= 0:
        raise MediaPipelineError(
            "ERR_EMPTY_FILE",
            "upload_init",
            "Выбран пустой файл (0 байт).",
            status_code=400,
        )

    max_size = ROLE_MAX_SIZE_BYTES[clean_role]
    if total_size > max_size:
        raise MediaPipelineError(
            "ERR_FILE_TOO_LARGE",
            "upload_init",
            f"Размер файла превышает лимит для '{clean_role}'.",
            status_code=413,
        )

    eff_chunk = max(64 * 1024, min(int(chunk_size or DEFAULT_CHUNK_BYTES), MAX_CHUNK_BYTES))
    cleanup_stale_uploads(media_dir)

    disk_free = shutil.disk_usage(Path(media_dir).resolve()).free
    required_free = int(total_size) * 2 + 64 * 1024 * 1024
    if disk_free < required_free:
        raise MediaPipelineError(
            "ERR_DISK_LOW_SPACE",
            "upload_init",
            "Недостаточно свободного места на диске для загрузки и обработки файла.",
            status_code=507,
        )

    upload_id = "upl_" + secrets.token_hex(12)
    total_chunks = max(1, math.ceil(total_size / eff_chunk))
    udir = _upload_dir(media_dir, upload_id)
    udir.mkdir(parents=True, exist_ok=True)
    raw_name = f"raw{ext}"
    (udir / raw_name).write_bytes(b"")

    meta = {
        "upload_id": upload_id,
        "role": clean_role,
        "ext": ext,
        "raw_filename": raw_name,
        "pnr": pnr,
        "total_size": int(total_size),
        "chunk_size": int(eff_chunk),
        "total_chunks": int(total_chunks),
        "received_chunks": [],
        "completed": False,
        "created_at": time.time(),
    }
    _write_meta(udir, meta)
    return {
        "upload_id": upload_id,
        "chunk_size": eff_chunk,
        "total_chunks": total_chunks,
    }


def write_chunk(media_dir: Path, upload_id: str, chunk_index: int, data: bytes) -> Dict[str, Any]:
    """Записывает бинарный чанк в файл staging без буферизации всего файла в памяти."""
    if len(data) > MAX_CHUNK_BYTES:
        raise MediaPipelineError(
            "ERR_FILE_TOO_LARGE",
            "upload_chunk",
            "Размер чанка превышает лимит 16 МБ.",
            status_code=413,
        )

    with _staging_lock:
        udir = _upload_dir(media_dir, upload_id)
        meta = _read_meta(udir)
        if meta.get("completed"):
            raise MediaPipelineError(
                "ERR_UPLOAD_ALREADY_COMPLETED",
                "upload_chunk",
                "Загрузка уже завершена.",
                status_code=400,
            )

        total_chunks = int(meta["total_chunks"])
        chunk_size = int(meta["chunk_size"])
        total_size = int(meta["total_size"])
        if chunk_index < 0 or chunk_index >= total_chunks:
            raise MediaPipelineError(
                "ERR_INVALID_CHUNK_INDEX",
                "upload_chunk",
                "Некорректный индекс чанка.",
                status_code=400,
            )

        offset = chunk_index * chunk_size
        expected_len = min(chunk_size, total_size - offset)
        if len(data) != expected_len:
            raise MediaPipelineError(
                "ERR_CHUNK_SIZE_MISMATCH",
                "upload_chunk",
                f"Неверный размер чанка {chunk_index}: получено {len(data)}, ожидалось {expected_len}.",
                status_code=400,
            )

        raw_path = udir / meta["raw_filename"]
        with open(raw_path, "r+b") as f:
            f.seek(offset)
            f.write(data)

        received: List[int] = list(meta.get("received_chunks") or [])
        if chunk_index not in received:
            received.append(chunk_index)
            received.sort()
            meta["received_chunks"] = received
            _write_meta(udir, meta)

        return {
            "upload_id": upload_id,
            "chunk_index": chunk_index,
            "received_count": len(received),
            "total_chunks": total_chunks,
        }


def complete_upload(media_dir: Path, upload_id: str) -> Dict[str, Any]:
    """Проверяет комплектность всех чанков, валидирует файл и возвращает его метаданные."""
    udir = _upload_dir(media_dir, upload_id)
    with _staging_lock:
        meta = _read_meta(udir)
        total_chunks = int(meta["total_chunks"])
        received = set(int(i) for i in (meta.get("received_chunks") or []))
        if len(received) != total_chunks:
            raise MediaPipelineError(
                "ERR_INCOMPLETE_UPLOAD",
                "upload_complete",
                f"Получены не все части файла ({len(received)} из {total_chunks}).",
                status_code=400,
            )

    raw_path = udir / meta["raw_filename"]
    if not raw_path.is_file() or raw_path.stat().st_size != int(meta["total_size"]):
        raise MediaPipelineError(
            "ERR_INCOMPLETE_UPLOAD",
            "upload_complete",
            "Итоговый размер загруженного файла не совпадает с заявленным.",
            status_code=400,
        )

    role = str(meta["role"])
    ext = str(meta["ext"])
    out: Dict[str, Any] = {
        "upload_id": upload_id,
        "role": role,
        "size_bytes": int(meta["total_size"]),
    }

    if role in ("video", "trailer", "short"):
        vmeta = extract_video_metadata(raw_path)
        is_frag, has_faststart = is_fragmented_mp4(raw_path) if ext == ".mp4" else (False, False)
        out.update(
            {
                "width": vmeta["width"],
                "height": vmeta["height"],
                "duration_seconds": vmeta["duration_seconds"],
                "duration_formatted": vmeta["duration_formatted"],
                "quality_label": vmeta["quality_label"],
                "is_fragmented": bool(is_frag),
                "has_faststart": bool(has_faststart),
            }
        )
    elif role == "icon" and ext == ".svg":
        validate_svg_bytes(raw_path.read_bytes())
    else:
        try:
            with Image.open(raw_path) as img:
                img.verify()
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            cleanup_upload(media_dir, upload_id)
            raise MediaPipelineError(
                "ERR_CORRUPT_IMAGE",
                "upload_complete",
                "Загруженный файл не является корректным изображением.",
                tech_details=str(exc),
            ) from exc

    with _staging_lock:
        meta = _read_meta(udir)
        meta["completed"] = True
        meta["metadata"] = out
        _write_meta(udir, meta)

    return out


def get_completed_upload_path(
    media_dir: Path,
    upload_id: str,
    expected_roles: Set[str],
) -> Path:
    """Возвращает путь к завершённой загрузке или выбрасывает MediaPipelineError."""
    udir = _upload_dir(media_dir, upload_id)
    meta = _read_meta(udir)
    if not meta.get("completed"):
        raise MediaPipelineError(
            "ERR_UPLOAD_NOT_COMPLETED",
            "upload",
            "Загрузка файла ещё не завершена.",
            status_code=400,
        )
    if str(meta.get("role")) not in expected_roles:
        raise MediaPipelineError(
            "ERR_INVALID_ROLE",
            "upload",
            "Загруженный файл не соответствует типу целевого поля.",
            status_code=400,
        )
    raw_path = udir / meta["raw_filename"]
    if not raw_path.is_file():
        raise MediaPipelineError(
            "ERR_UPLOAD_NOT_FOUND",
            "upload",
            "Временный файл загрузки не найден.",
            status_code=404,
        )
    return raw_path
