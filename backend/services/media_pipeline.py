"""Конвейер конвертации и валидации медиафайлов (WebP, безопасный SVG, монолитный faststart MP4)."""

from __future__ import annotations

import logging
import os
import re
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, FrozenSet, Optional, Set

from PIL import Image, ImageOps, UnidentifiedImageError

from backend.utils.video_meta import extract_video_metadata
from scripts.remux_to_monolithic import ensure_monolithic_mp4, is_fragmented_mp4

logger = logging.getLogger("bochflix.media_pipeline")

VIDEO_EXTENSIONS: FrozenSet[str] = frozenset({".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v"})
IMAGE_EXTENSIONS: FrozenSet[str] = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff"})
ICON_EXTENSIONS: FrozenSet[str] = frozenset({".svg", ".png", ".webp"})

ALLOWED_EXTENSIONS_BY_ROLE: Dict[str, FrozenSet[str]] = {
    "video": VIDEO_EXTENSIONS,
    "trailer": VIDEO_EXTENSIONS,
    "short": VIDEO_EXTENSIONS,
    "poster": IMAGE_EXTENSIONS,
    "desktop": IMAGE_EXTENSIONS,
    "mobile": IMAGE_EXTENSIONS,
    "logo": IMAGE_EXTENSIONS,
    "icon": ICON_EXTENSIONS,
}

_SAFE_SVG_TAGS: FrozenSet[str] = frozenset(
    {
        "svg",
        "g",
        "path",
        "circle",
        "ellipse",
        "rect",
        "line",
        "polyline",
        "polygon",
        "defs",
        "lineargradient",
        "radialgradient",
        "stop",
        "clippath",
        "title",
        "desc",
        "mask",
    }
)
_DANGEROUS_SVG_PATTERNS = re.compile(
    r"<!\s*(?:DOCTYPE|ENTITY)|<\s*script|javascript\s*:|data\s*:\s*text/html",
    re.IGNORECASE,
)


class MediaPipelineError(Exception):
    """Структурированная ошибка обработки медиафайла для HTTP API."""

    def __init__(
        self,
        code: str,
        stage: str,
        message: str,
        *,
        status_code: int = 422,
        retryable: bool = False,
        tech_details: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.stage = stage
        self.message = message
        self.status_code = status_code
        self.retryable = retryable
        self.tech_details = tech_details

    def to_detail(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "code": self.code,
            "stage": self.stage,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.tech_details:
            payload["tech_details"] = self.tech_details[:400]
        return payload


def _local_tag_name(tag: str) -> str:
    if "}" in tag:
        tag = tag.rsplit("}", 1)[-1]
    return tag.strip().lower()


def validate_svg_bytes(raw_bytes: bytes) -> None:
    """Проверяет SVG на отсутствие скриптов, event-обработчиков и внешних URL."""
    if not raw_bytes or len(raw_bytes) > 2 * 1024 * 1024:
        raise MediaPipelineError(
            "ERR_UNSAFE_SVG",
            "icon_sanitize",
            "SVG-файл пустой или превышает лимит 2 МБ.",
        )
    try:
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MediaPipelineError(
            "ERR_UNSAFE_SVG",
            "icon_sanitize",
            "SVG-файл должен быть в кодировке UTF-8.",
            tech_details=str(exc),
        ) from exc

    if _DANGEROUS_SVG_PATTERNS.search(raw_text):
        raise MediaPipelineError(
            "ERR_UNSAFE_SVG",
            "icon_sanitize",
            "SVG содержит запрещённые конструкции (script, DOCTYPE, ENTITY или javascript:).",
        )

    try:
        root = ET.fromstring(raw_text)
    except ET.ParseError as exc:
        raise MediaPipelineError(
            "ERR_UNSAFE_SVG",
            "icon_sanitize",
            "SVG-документ повреждён или не является валидным XML.",
            tech_details=str(exc),
        ) from exc

    if _local_tag_name(root.tag) != "svg":
        raise MediaPipelineError(
            "ERR_UNSAFE_SVG",
            "icon_sanitize",
            "Корневым элементом SVG должен быть тег <svg>.",
        )

    for elem in root.iter():
        tag = _local_tag_name(elem.tag)
        if tag not in _SAFE_SVG_TAGS:
            raise MediaPipelineError(
                "ERR_UNSAFE_SVG",
                "icon_sanitize",
                f"Неразрешённый тег <{tag}> в SVG.",
            )
        for attr_name, attr_val in elem.attrib.items():
            clean_attr = _local_tag_name(attr_name)
            val_str = str(attr_val or "").strip()
            if clean_attr.startswith("on"):
                raise MediaPipelineError(
                    "ERR_UNSAFE_SVG",
                    "icon_sanitize",
                    f"Запрещённый атрибут события '{clean_attr}' в SVG.",
                )
            lower_val = val_str.lower()
            if "javascript:" in lower_val or "vbscript:" in lower_val or "data:text/html" in lower_val:
                raise MediaPipelineError(
                    "ERR_UNSAFE_SVG",
                    "icon_sanitize",
                    "SVG содержит потенциально опасный URI.",
                )
            if clean_attr in ("href", "src") and (
                lower_val.startswith("http://")
                or lower_val.startswith("https://")
                or lower_val.startswith("//")
            ):
                raise MediaPipelineError(
                    "ERR_UNSAFE_SVG",
                    "icon_sanitize",
                    "Внешние ссылки внутри SVG-иконок запрещены.",
                )


def sanitize_svg_icon(src_path: Path, dst_path: Path) -> Path:
    """Проверяет SVG и атомарно записывает его в dst_path."""
    raw_bytes = Path(src_path).read_bytes()
    validate_svg_bytes(raw_bytes)
    dst_path = Path(dst_path)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dst_path.with_name(f".{dst_path.name}.tmp")
    try:
        tmp_path.write_bytes(raw_bytes)
        os.replace(tmp_path, dst_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return dst_path


def process_image_to_webp(src_path: Path, dst_path: Path, role: str) -> Path:
    """Оптимизирует изображение в WebP без EXIF с пресетами по роли."""
    src_path = Path(src_path)
    dst_path = Path(dst_path)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dst_path.with_name(f".{dst_path.stem}.{os.getpid()}.webp.tmp")

    try:
        with Image.open(src_path) as img:
            transposed = ImageOps.exif_transpose(img)
            if role == "poster":
                work = transposed.convert("RGB")
                if work.width > 480:
                    new_h = max(1, round(work.height * (480 / work.width)))
                    work = work.resize((480, new_h), Image.Resampling.LANCZOS)
                save_kwargs = {"format": "WEBP", "quality": 80, "method": 4}
            elif role == "logo":
                work = transposed.convert("RGBA")
                if work.width > 500:
                    new_h = max(1, round(work.height * (500 / work.width)))
                    work = work.resize((500, new_h), Image.Resampling.LANCZOS)
                save_kwargs = {"format": "WEBP", "quality": 82, "method": 4}
            elif role == "icon":
                work = transposed.convert("RGBA")
                if work.width > 128 or work.height > 128:
                    work.thumbnail((128, 128), Image.Resampling.LANCZOS)
                save_kwargs = {"format": "WEBP", "quality": 90, "method": 4}
            else:
                work = transposed.convert("RGB")
                save_kwargs = {"format": "WEBP", "quality": 95, "method": 4}

            work.save(tmp_path, **save_kwargs)
        os.replace(tmp_path, dst_path)
        return dst_path
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise MediaPipelineError(
            "ERR_CORRUPT_IMAGE",
            "image_webp",
            f"Не удалось обработать изображение для слота '{role}'.",
            tech_details=str(exc),
        ) from exc
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def process_video_to_monolithic(src_path: Path, dst_path: Path) -> Dict[str, Any]:
    """Приводит видеофайл к монолитному faststart MP4 и извлекает метаданные."""
    src_path = Path(src_path)
    dst_path = Path(dst_path)
    try:
        ok = ensure_monolithic_mp4(src_path, dst_path)
    except Exception as exc:
        raise MediaPipelineError(
            "ERR_MP4_REMUX_FAILED",
            "video_remux",
            "Не удалось перепаковать видео в монолитный faststart MP4.",
            retryable=True,
            tech_details=str(exc),
        ) from exc

    if not ok or not dst_path.is_file() or dst_path.stat().st_size == 0:
        raise MediaPipelineError(
            "ERR_MP4_REMUX_FAILED",
            "video_remux",
            "Конвертация видео завершилась с ошибкой: итоговый MP4 не создан.",
            retryable=True,
        )

    is_frag, has_faststart = is_fragmented_mp4(dst_path)
    if is_frag or not has_faststart:
        try:
            dst_path.unlink()
        except OSError:
            pass
        raise MediaPipelineError(
            "ERR_MP4_REMUX_FAILED",
            "video_verify",
            "Итоговый файл не прошёл проверку монолитности (faststart MP4).",
            retryable=True,
        )

    return extract_video_metadata(dst_path)


def resolve_local_media_file(web_path: Optional[str], media_dir: Path) -> Optional[Path]:
    """Безопасно сопоставляет веб-путь (/media/... или /movie/video/...) с файлом внутри media_dir."""
    if not web_path or not isinstance(web_path, str):
        return None
    s = web_path.strip()
    base_media = Path(media_dir).resolve()
    rel: Optional[str] = None
    if s.startswith("/media/"):
        rel = s[len("/media/") :]
    elif s.startswith("/movie/video/"):
        rel = "video/" + s[len("/movie/video/") :]
    if not rel or ".." in rel or rel.startswith("/") or "\\" in rel:
        return None
    try:
        candidate = (base_media / rel).resolve()
    except OSError:
        return None
    if not candidate.is_relative_to(base_media):
        return None
    return candidate


def safe_unlink_media_path(web_path: Optional[str], media_dir: Path) -> bool:
    """Удаляет медиафайл по веб-пути, не выходя за пределы media_dir."""
    target = resolve_local_media_file(web_path, media_dir)
    if target is None or not target.is_file():
        return False
    try:
        target.unlink()
        return True
    except OSError:
        return False
