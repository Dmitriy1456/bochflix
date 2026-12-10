#!/usr/bin/env python3
"""
CLI-утилита для интерактивного наполнения и управления базой данных кинохостинга Bochflix.
Реализует пошаговый мастер добавления фильмов:
1. Генерация PNR (цифры 0-9 и латинские согласные);
2. Запрос пути к исходному видеофайлу;
3. Автоматический парсинг метаданных видео (длительность 'X ч Y мин', качество 'FHD' и т.д.);
4. Перемещение и переименование видеофайла в media/video/<PNR>.mp4;
5. Ручной ввод названия, описания, баннеров, выбор категории и флага is_hero_banner;
6. Предпоказ карточки и подтверждение сохранения в БД.
"""

import re
import sys
import shutil
import argparse
import subprocess
from pathlib import Path
from typing import Optional, List, Tuple, Dict, Any

from auth.config import get_settings as get_auth_settings
from backend.config import BASE_DIR, settings
from backend.database import SessionLocal, init_db
from backend.models import Movie, Category, Episode, resolve_icon_url
from backend.utils.pnr import generate_pnr, is_valid_pnr, PNR_ALPHABET, PNR_LENGTH
from backend.utils.rating_sync import (
    extract_imdb_id,
    fetch_omdb_by_id,
    search_omdb,
    sync_movie_rating,
    sync_stale_ratings,
    utc_now_iso,
)
from backend.utils.video_meta import (
    extract_video_metadata,
    format_duration,
    map_resolution_to_label,
    normalize_duration_str,
    normalize_quality_str,
)
from user_data.db import open_connection
from user_data.shorts_config import get_media_dir
from user_data.shorts_db import (
    admin_create_short,
    admin_delete_short,
    cleanup_deleted_shorts_user_data,
    init_shorts_db,
    invalidate_shorts_feed_cache,
)

try:
    from scripts.remux_to_monolithic import ensure_monolithic_mp4, is_fragmented_mp4, remux_file_to_monolithic
except ImportError:
    sys.path.insert(0, str(BASE_DIR))
    from scripts.remux_to_monolithic import ensure_monolithic_mp4, is_fragmented_mp4, remux_file_to_monolithic


def check_and_remux_video(video_path: Path) -> bool:
    """
    Проверяет структуру видеофайла перед сохранением фильма в БД:
    1. Если фильм уже монолитный и с faststart (moov в начале) — пропускает без изменений.
    2. Если фильм фрагментарный (fMP4 с атомами moof/mdat) — запускает автоматическую 
       stream-copy перепаковку (склейку) в монолитный MP4 с атомом moov в начале файла.
    3. Если фильм монолитный, но атом moov расположен в конце — оптимизирует faststart.
    Возвращает True в случае успеха (или если файл уже валиден), False при сбое склейки.
    """
    video_path = Path(video_path).resolve()
    if not video_path.is_file():
        print(f"  [X] Ошибка: видеофайл не найден: {video_path}")
        return False

    print(f"\n[*] Проверка структуры видеофайла: {video_path.name}...")
    is_frag, has_faststart = is_fragmented_mp4(video_path)

    if is_frag:
        print(f"  [!] Обнаружен фрагментированный MP4 файл (fMP4 с фрагментами moof).")
        print(f"  [*] Запуск автоматической перепаковки (склейки) в монолитный faststart MP4...")
        success = remux_file_to_monolithic(video_path, in_place=True)
        if not success:
            print(f"  [X] ОШИБКА: Не удалось склеить фрагментированное видео в монолитный файл!")
            return False
        print(f"  [+] Видео успешно склеено и преобразовано в монолитный MP4!")
        return True
    elif not has_faststart:
        print(f"  [!] Видео монолитное, но атом moov расположен в конце файла.")
        print(f"  [*] Оптимизация moov в начало файла (faststart) для мгновенного старта воспроизведения...")
        success = remux_file_to_monolithic(video_path, in_place=True)
        if not success:
            print(f"  [!] Предупреждение: не удалось переместить moov, сохраняем как есть.")
        else:
            print(f"  [+] Faststart успешно применен!")
        return True
    else:
        print(f"  [+] Видеофайл уже является монолитным MP4 с faststart (проверка пройдена).")
        return True

VIDEO_STORAGE_DIR = BASE_DIR / "media" / "video"
POSTER_STORAGE_DIR = BASE_DIR / "media" / "posters"
BANNER_STORAGE_DIR = BASE_DIR / "media" / "banners"
LOGO_STORAGE_DIR = BASE_DIR / "media" / "logos"
TRAILER_STORAGE_DIR = BASE_DIR / "media" / "trailers"
SHORTS_STORAGE_DIR = BASE_DIR / "media" / "shorts"

for _dir in (VIDEO_STORAGE_DIR, POSTER_STORAGE_DIR, BANNER_STORAGE_DIR, LOGO_STORAGE_DIR, TRAILER_STORAGE_DIR, SHORTS_STORAGE_DIR):
    _dir.mkdir(parents=True, exist_ok=True)


def print_banner():
    print("""
====================================================================
          BOCHFLIX — УТИЛИТА НАПОЛНЕНИЯ И УПРАВЛЕНИЯ БД
====================================================================
""")


def clean_input_path(raw_path: str) -> str:
    """Очищает путь от кавычек и экранированных пробелов при перетаскивании из Finder (drag-and-drop)."""
    val = raw_path.strip().strip("'\"")
    # Убираем экранирование обратными слэшами на macOS/Linux (e.g. My\ Video.mp4)
    val = val.replace("\\ ", " ").replace("\\(", "(").replace("\\)", ")")
    return val


def prompt_non_empty(prompt_text: str, default: Optional[str] = None) -> str:
    """Запрашивает у пользователя непустую строку с возможностью дефолтного значения."""
    suffix = f" [{default}]" if default else ""
    while True:
        try:
            val = input(f"{prompt_text}{suffix}: ").strip()
            if not val and default is not None:
                return default
            if val:
                return val
            print("  [!] Поле не может быть пустым. Пожалуйста, введите значение.")
        except (KeyboardInterrupt, EOFError):
            print("\n  [!] Ввод прерван.")
            sys.exit(0)


IMAGE_MEDIA_SUBDIRS = {"logos", "posters", "banners"}
CONVERTIBLE_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".tiff", ".tif", ".bmp"}
TO_WEBP_SCRIPT_CANDIDATES = (
    Path.home() / "to_webp.sh",
    BASE_DIR / "scripts" / "to_webp.sh",
)


def _find_to_webp_script() -> Optional[Path]:
    for candidate in TO_WEBP_SCRIPT_CANDIDATES:
        if candidate.is_file():
            return candidate
    return None


def optimize_image_to_webp(source_file: Path, dest_webp: Path, media_type: str = "auto") -> bool:
    """
    Конвертирует и оптимизирует изображение в WebP через to_webp.sh:
    - logo<=500px (q=82), poster<=480px (q=80);
    - mobile и desktop баннеры сохраняются в исходном разрешении и максимальном качестве (q=100).
    Возвращает True при успешной конвертации, False если файл не является валидным изображением
    или утилита недоступна (в этом случае process_media_file выполнит обычное копирование).
    """
    script_path = _find_to_webp_script()
    preset = media_type if media_type in ("logo", "poster", "mobile", "desktop") else "auto"

    if script_path is not None:
        cmd = ["bash", str(script_path), "--type", preset, "-o", str(dest_webp), str(source_file)]
    else:
        cwebp_bin = shutil.which("cwebp") or ("/opt/homebrew/bin/cwebp" if Path("/opt/homebrew/bin/cwebp").is_file() else None)
        if not cwebp_bin:
            return False
        presets = {
            "logo": (82, 500, 90),
            "poster": (80, 480, None),
            "mobile": (100, 0, None),
            "desktop": (100, 0, None),
        }
        quality, max_w, alpha_q = presets.get(preset, (80, 0, None))
        cmd = [cwebp_bin, "-quiet", "-q", str(quality), "-m", "6", "-mt"]
        if alpha_q is not None:
            cmd.extend(["-alpha_q", str(alpha_q)])
        if max_w > 0:
            cmd.extend(["-resize", str(max_w), "0", "-resize_mode", "down_only"])
        cmd.extend([str(source_file), "-o", str(dest_webp)])

    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, check=False)
        if res.returncode == 0 and dest_webp.is_file() and dest_webp.stat().st_size > 0:
            return True
    except (OSError, subprocess.SubprocessError):
        pass

    return False


def process_media_file(
    user_input: Optional[str],
    media_subdir: str,
    pnr: str,
    suffix: str,
    default_ext: str = ".webp",
) -> Optional[str]:
    """
    Обрабатывает ввод медиафайла:
    1. Если ввод пустой/None -> возвращает None.
    2. Очищает от кавычек и экранированных пробелов (drag-and-drop из Finder).
    3. Если передан существующий локальный файл на диске:
       - Для изображений (logos, posters, banners) автоматически прогоняет через to_webp.sh
         (конвертация в .webp с качеством ~80% и ограничением ширины под роль).
       - Копирует/сохраняет его в целевую папку media/{media_subdir}/ строго по паттерну:
         * logo:     media/logos/<PNR>_logo.webp
         * trailer:  media/trailers/<PNR>_trailer.<ext>
         * poster:   media/posters/<PNR>_poster.webp
         * desktop:  media/banners/<PNR>_desktop.webp
         * mobile:   media/banners/<PNR>_mobile.webp
       - Возвращает относительный веб-путь от корня веб-сервера:
         /media/{media_subdir}/<PNR>_<suffix>.<ext>
    4. Если передан внешний абсолютный URL (http://, https://, data:) -> возвращает как есть.
    5. Если путь уже относительный веб-путь (/media/..., /images/...) -> возвращает его.
    """
    if not user_input or not str(user_input).strip():
        return None

    clean_path = clean_input_path(user_input)
    if not clean_path:
        return None

    # Внешние абсолютные URL
    if clean_path.startswith(("http://", "https://", "data:")):
        return clean_path

    # Проверяем локальный файл на диске (включая ~ и относительные пути)
    expanded = Path(clean_path).expanduser().resolve()
    if expanded.is_file():
        ext = expanded.suffix.lower() or default_ext
        dest_dir = BASE_DIR / "media" / media_subdir
        dest_dir.mkdir(parents=True, exist_ok=True)

        # Автоматическая конвертация и оптимизация растровых изображений в WebP через to_webp.sh
        if media_subdir in IMAGE_MEDIA_SUBDIRS and ext in CONVERTIBLE_IMAGE_EXTS:
            webp_filename = f"{pnr}_{suffix}.webp" if suffix else f"{pnr}.webp"
            dest_webp = (dest_dir / webp_filename).resolve()
            if optimize_image_to_webp(expanded, dest_webp, media_type=suffix):
                size_kb = dest_webp.stat().st_size / 1024
                print(
                    f"  [+] Оптимизировано в WebP (media/{media_subdir}/): "
                    f"\033[1;32m{webp_filename}\033[0m ({size_kb:.1f} КБ)"
                )
                return f"/media/{media_subdir}/{webp_filename}"

        dest_filename = f"{pnr}_{suffix}{ext}" if suffix else f"{pnr}{ext}"
        dest_file = (dest_dir / dest_filename).resolve()

        if expanded != dest_file:
            shutil.copy2(expanded, dest_file)
            print(f"  [+] Файл перенесен/скопирован в media/{media_subdir}/: \033[1;32m{dest_filename}\033[0m")

        web_url = f"/media/{media_subdir}/{dest_filename}"
        return web_url

    # Если передан уже относительный веб-путь
    if clean_path.startswith("/media/") or clean_path.startswith("/images/"):
        return clean_path

    if clean_path.startswith("/"):
        return clean_path

    return f"/media/{media_subdir}/{clean_path}"


def process_icon_file(user_input: Optional[str], slug: str) -> Optional[str]:
    """
    Обрабатывает путь к иконке (локальный файл, имя файла или веб-URL).
    Если указан локальный файл — копирует в media/icons/<slug>.<ext> и возвращает /media/icons/<slug>.<ext>.
    """
    if not user_input or not str(user_input).strip():
        return None
    clean = clean_input_path(user_input)
    return resolve_icon_url(clean, slug=slug)


def select_categories_interactive(db) -> List[Category]:
    """Интерактивный выбор категорий: принимает номера категорий (например '1, 4')."""
    from backend.utils.category_parser import parse_category_ids

    categories = db.query(Category).order_by(Category.id.asc()).all()
    if not categories:
        init_db()
        categories = db.query(Category).order_by(Category.id.asc()).all()

    cats_dict = {c.id: c for c in categories}
    all_movies = db.query(Movie).all()

    # Считаем количество фильмов в каждой категории
    counts = {}
    for m in all_movies:
        for cid in m.parsed_category_ids:
            counts[cid] = counts.get(cid, 0) + 1

    print("\n--- ВЫБОР КАТЕГОРИЙ (укажите ID через запятую, например '1, 4') ---")
    for cat in categories:
        count = counts.get(cat.id, 0)
        icon_str = f" [иконка: {cat.icon_path}]" if cat.icon_path else ""
        print(f"  {cat.id}) {cat.name} (slug: {cat.slug}) [фильмов: {count}]{icon_str}")
    print("  +) Создать новую категорию")

    while True:
        raw_choice = input("\nВведите ID категорий через запятую (например '1, 4') [1]: ").strip() or "1"
        if raw_choice in ("+", "new", "n", "создать"):
            cat_name = prompt_non_empty("Название новой категории (например, 'Боевики')")
            from backend.routes.movies import get_or_create_category
            from backend.schemas import slugify
            cat_slug = slugify(cat_name)
            icon_in = input("URL/путь иконки (Enter для дефолтной): ").strip() or None
            icon_clean = process_icon_file(icon_in, cat_slug)
            new_cat, created = get_or_create_category(db, cat_name, slug=cat_slug, icon_path=icon_clean)
            if created:
                print(f"  [+] Создана категория: '{new_cat.name}' (ID: {new_cat.id}) [иконка: {new_cat.icon_url}]")
            else:
                print(f"  [!] Категория '{new_cat.name}' уже существовала в базе (ID: {new_cat.id}) [иконка: {new_cat.icon_url}]")
            return [new_cat]

        ids = parse_category_ids(raw_choice)
        selected = [cats_dict[cid] for cid in ids if cid in cats_dict]
        if selected:
            cat_titles = ", ".join(c.name for c in selected)
            print(f"  [OK] Закреплено категорий: {len(selected)} ({cat_titles})")
            return selected

        print("  [!] Не удалось распознать указанные ID. Повторите ввод.")


def _prompt_video_and_parse(prompt_label: str = "Укажите путь к видеофайлу (или перетащите файл сюда): ") -> Optional[Tuple[Path, str, str]]:
    """Запрашивает путь к видеофайлу и извлекает метаданные (длительность, качество)."""
    while True:
        raw_video_path = input(prompt_label).strip()
        clean_vpath = clean_input_path(raw_video_path)
        source_video = Path(clean_vpath).expanduser().resolve()

        if not clean_vpath:
            print("  [!] Путь не может быть пустым.")
            continue
        if not source_video.is_file():
            print(f"  [X] Файл не найден: {source_video}")
            retry = input("  Попробовать снова? (y/n) [y]: ").strip().lower()
            if retry in ("n", "no", "н", "нет"):
                return None
            continue
        break

    try:
        meta = extract_video_metadata(source_video)
        print(f"  [+] Видео успешно распознано (движок: {meta['backend']}):")
        print(f"      - Разрешение кадра: {meta['width']}x{meta['height']}")
        print(f"      - Качество:         \033[1;33m{meta['quality_label']}\033[0m")
        print(f"      - Длительность:     \033[1;32m{meta['duration_formatted']}\033[0m ({meta['duration_seconds']} сек)")
        print(f"      - Размер файла:     {meta['file_size_bytes'] / (1024*1024):.1f} МБ")
        duration = meta["duration_formatted"]
        quality = meta["quality_label"]
    except Exception as e:
        print(f"  [!] Предупреждение парсера: {e}")
        print("  Ввод параметров вручную:")
        duration = prompt_non_empty("Длительность (например, '2 ч 15 мин' или '45 мин')", default="45 мин")
        quality = prompt_non_empty("Качество (например, 'FHD', '720p HD', '4K')", default="FHD")

    return source_video, normalize_duration_str(duration), normalize_quality_str(quality)


def _move_video_to_storage(source_video: Path, dest_video: Path) -> None:
    """Перемещает (или копирует) видеофайл в хранилище media/video/."""
    VIDEO_STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    if source_video.resolve() != dest_video.resolve():
        print(f"  Перемещение: {source_video.name} -> media/video/{dest_video.name} ...")
        try:
            shutil.move(str(source_video), str(dest_video))
            print(f"  [OK] Файл успешно перемещен в: {dest_video}")
        except Exception as e:
            print(f"  [!] Ошибка перемещения ({e}). Выполняем копирование...")
            shutil.copy2(str(source_video), str(dest_video))
            print(f"  [OK] Файл успешно скопирован в: {dest_video}")
    else:
        print(f"  [OK] Файл уже находится в целевой директории: {dest_video}")


def _prompt_and_save_single_episode(db, movie: Movie, default_season: int = 1, default_episode: int = 1) -> Optional[Episode]:
    """Интерактивно запрашивает параметры одной серии, обрабатывает видео и сохраняет в таблицу episodes."""
    print(f"\n--- ДОБАВЛЕНИЕ СЕРИИ ДЛЯ СЕРИАЛА '{movie.title}' [{movie.pnr}] ---")
    while True:
        s_raw = input(f"Номер сезона [{default_season}]: ").strip() or str(default_season)
        e_raw = input(f"Номер серии [{default_episode}]: ").strip() or str(default_episode)
        if not (s_raw.isdigit() and e_raw.isdigit()) or int(s_raw) < 1 or int(e_raw) < 1:
            print("  [!] Номера сезона и серии должны быть целыми числами >= 1.")
            continue
        season_num = int(s_raw)
        episode_num = int(e_raw)
        exists = (
            db.query(Episode.id)
            .filter(Episode.movie_id == movie.id, Episode.season == season_num, Episode.episode == episode_num)
            .first()
        )
        if exists:
            print(f"  [X] Серия {season_num} сезон, {episode_num} серия уже существует в БД! Укажите другой номер.")
            default_episode = episode_num + 1
            continue
        break

    ep_title_raw = input("Название серии (опционально) [Enter для пропуска]: ").strip()
    ep_title = ep_title_raw or None

    parsed = _prompt_video_and_parse(f"Путь к видеофайлу серии (S{season_num:02d}E{episode_num:02d}): ")
    if not parsed:
        print("  [-] Добавление серии отменено.")
        return None

    source_video, ep_duration, ep_quality = parsed
    ep_filename = f"{movie.pnr}_s{season_num:02d}e{episode_num:02d}.mp4"
    dest_video = VIDEO_STORAGE_DIR / ep_filename
    _move_video_to_storage(source_video, dest_video)

    video_ready = check_and_remux_video(dest_video)
    if not video_ready:
        print("  [X] ОШИБКА: Серия не добавлена из-за сбоя обработки видеофайла.")
        return None

    video_url = f"/movie/video/{ep_filename}"
    ep = Episode(
        movie_id=movie.id,
        season=season_num,
        episode=episode_num,
        title=ep_title,
        duration=ep_duration,
        quality=ep_quality,
        video_url=video_url,
    )
    db.add(ep)
    db.commit()
    db.refresh(ep)
    print(f"  \033[1;32m[+] Серия сохранена:\033[0m {season_num} сезон, {episode_num} серия ({ep_duration}, {ep_quality}) -> {video_url}")
    return ep


def add_episodes_to_existing_series(pnr: Optional[str] = None):
    """Интерактивная догрузка серий в существующий сериал по PNR."""
    init_db()
    db = SessionLocal()
    try:
        if not pnr:
            series_list = db.query(Movie).filter(Movie.is_series == True).order_by(Movie.id.asc()).all()
            if not series_list:
                print("\n[!] В базе данных пока нет сериалов. Сначала добавьте сериал через пункт 1.\n")
                return
            print("\n--- ДОСТУПНЫЕ СЕРИАЛЫ В БД ---")
            for s in series_list:
                ep_count = len(s.episodes or [])
                print(f"  [{s.pnr}] {s.title} (серий: {ep_count})")
            pnr = input("\nВведите 6-значный PNR сериала: ").strip().upper()
            if not pnr:
                return

        clean_pnr = pnr.strip().upper()
        movie = db.query(Movie).filter(Movie.pnr == clean_pnr).first()
        if not movie:
            print(f"\n[X] Запись с PNR '{clean_pnr}' не найдена в БД.\n")
            return
        if not movie.is_series:
            print(f"\n[X] '{movie.title}' [{clean_pnr}] — это обычный фильм, а не сериал. Добавление серий запрещено.\n")
            return

        existing_eps = sorted(movie.episodes or [], key=lambda e: (e.season, e.episode))
        if existing_eps:
            last_ep = existing_eps[-1]
            next_season = last_ep.season
            next_episode = last_ep.episode + 1
            print(f"\n[*] Последняя загруженная серия: {last_ep.season} сезон, {last_ep.episode} серия.")
        else:
            next_season = 1
            next_episode = 1

        while True:
            saved = _prompt_and_save_single_episode(db, movie, default_season=next_season, default_episode=next_episode)
            if saved:
                next_season = saved.season
                next_episode = saved.episode + 1
            more = input("\nХотите загрузить ещё одну серию? (y/n) [y]: ").strip().lower()
            if more in ("n", "no", "н", "нет"):
                print("\n[+] Загрузка серий завершена.\n")
                break
    finally:
        db.close()


def _prompt_manual_rating(prompt_text: str = "\nРейтинг (например, 8.5) [Enter для пропуска]: ") -> Optional[float]:
    """Безопасный ручной ввод оценки в диапазоне 0.0..10.0."""
    while True:
        raw = input(prompt_text).strip()
        if not raw:
            return None
        try:
            val = round(float(raw.replace(",", ".")), 1)
        except ValueError:
            print("  [!] Введите число от 0.0 до 10.0 или нажмите Enter для пропуска.")
            continue
        if 0.0 <= val <= 10.0:
            return val
        print("  [!] Рейтинг должен быть от 0.0 до 10.0.")


def _prompt_manual_year(prompt_text: str = "Год выпуска (например, 2024) [Enter для пропуска]: ") -> Optional[int]:
    """Безопасный ручной ввод года выпуска в диапазоне 1888..2100."""
    while True:
        raw = input(prompt_text).strip()
        if not raw:
            return None
        if raw.isdigit() and 1888 <= int(raw) <= 2100:
            return int(raw)
        print("  [!] Введите год из 4 цифр (1888..2100) или нажмите Enter для пропуска.")


def _prompt_imdb_and_rating(
    default_query: str = "",
    is_series: bool = False,
) -> Tuple[Optional[str], Optional[float], Optional[int], Optional[str], bool]:
    """
    Интерактивно привязывает IMDb ID и подтягивает рейтинг и год через OMDb API.
    Возвращает: (imdb_id, rating, year, rating_updated_at, rating_manual).
    """
    print("\n--- РЕЙТИНГ, ГОД И ПРИВЯЗКА IMDb (OMDb API) ---")
    print("  Можно ввести IMDb ID (например tt0468569), ссылку на imdb.com")
    print("  или название на английском для поиска (или Enter для пропуска).")

    while True:
        raw = input("IMDb ID / ссылка / англ. название [Enter для пропуска]: ").strip()
        if not raw:
            rating = _prompt_manual_rating("Рейтинг вручную (например, 8.5) [Enter для пропуска]: ")
            year = _prompt_manual_year()
            return None, rating, year, None, bool(rating is not None)

        direct_id = extract_imdb_id(raw)
        selected_id = direct_id

        if not selected_id:
            if not settings.OMDB_API_KEY.strip():
                print("  [!] OMDB_API_KEY не задан в .env — поиск по названию недоступен.")
                print("  [i] Введите IMDb ID вида tt0468569 или нажмите Enter для ручного ввода.")
                continue

            print(f"  [*] Поиск в OMDb: '{raw}'...")
            candidates, search_err = search_omdb(raw, is_series=is_series, limit=5)
            if search_err or not candidates:
                print(f"  [!] OMDb не нашёл вариантов: {search_err or 'пустой результат'}.")
                retry = input("  Попробовать другой запрос/ID? (y/n) [n]: ").strip().lower()
                if retry in ("y", "yes", "д", "да"):
                    continue
                rating = _prompt_manual_rating("Рейтинг вручную (например, 8.5) [Enter для пропуска]: ")
                year = _prompt_manual_year()
                return None, rating, year, None, bool(rating is not None)

            print("  Найденные варианты в OMDb:")
            for idx, cand in enumerate(candidates, start=1):
                print(f"    {idx}) {cand.title} ({cand.year}, {cand.media_type}) [{cand.imdb_id}]")
            print("    0) Не выбирать / ввести вручную")

            pick = input(f"  Выберите номер (0-{len(candidates)}) [1]: ").strip() or "1"
            if pick == "0":
                rating = _prompt_manual_rating("Рейтинг вручную (например, 8.5) [Enter для пропуска]: ")
                year = _prompt_manual_year()
                return None, rating, year, None, bool(rating is not None)
            if not pick.isdigit() or not (1 <= int(pick) <= len(candidates)):
                print("  [!] Некорректный выбор, попробуйте снова.")
                continue
            selected_id = candidates[int(pick) - 1].imdb_id

        # Есть selected_id (`tt...`)
        if not settings.OMDB_API_KEY.strip():
            print(f"  [!] OMDB_API_KEY не задан в .env. IMDb ID '{selected_id}' будет сохранён для автообновления позже.")
            rating = _prompt_manual_rating("Временный рейтинг вручную [Enter для пропуска]: ")
            year = _prompt_manual_year()
            return selected_id, rating, year, None, False

        print(f"  [*] Запрос рейтинга и года IMDb для {selected_id}...")
        res = fetch_omdb_by_id(selected_id)
        if res.ok and res.rating is not None:
            title_info = f" ({res.title})" if res.title else ""
            year_info = f", год: \033[1;32m{res.year}\033[0m" if res.year is not None else ", год: не указан"
            print(f"  \033[1;32m[+]\033[0m Получен рейтинг IMDb{title_info}: \033[1;32m{res.rating}\033[0m{year_info}")
            year_val = res.year if res.year is not None else _prompt_manual_year()
            return res.imdb_id or selected_id, res.rating, year_val, utc_now_iso(), False

        print(f"  \033[1;33m[!]\033[0m Не удалось получить оценку из OMDb ({res.error}).")
        print(f"  [i] IMDb ID '{selected_id}' сохранён — бэкенд автоматически подтянет данные при следующем обновлении.")
        rating = _prompt_manual_rating("Временный рейтинг вручную [Enter для пропуска]: ")
        if res.year is not None:
            print(f"  [+] Год выпуска из OMDb: {res.year}")
            year_val = res.year
        else:
            year_val = _prompt_manual_year()
        return selected_id, rating, year_val, None, False


def interactive_add_movie():
    """Пошаговый мастер добавления фильма или сериала."""
    init_db()
    db = SessionLocal()
    try:
        print("\n" + "=" * 70)
        print("      МАСТЕР ДОБАВЛЕНИЯ НОВОГО ФИЛЬМА ИЛИ СЕРИАЛА В КИНОХОСТИНГ")
        print("=" * 70)

        # Выбор типа контента: фильм или сериал
        print("\nЧто вы хотите загрузить?")
        print("  1) Фильм")
        print("  2) Сериал")
        type_choice = input("Ваш выбор (1-2) [1]: ").strip() or "1"
        is_series = type_choice in ("2", "сериал", "series", "s")
        entity_label = "СЕРИАЛА" if is_series else "ФИЛЬМА"
        print(f"  [OK] Выбран тип: \033[1;36m{'Сериал' if is_series else 'Фильм'}\033[0m")

        # ----------------------------------------------------------------------
        # ШАГ 1. Генерация PNR
        # ----------------------------------------------------------------------
        print(f"\n[Шаг 1/6] ГЕНЕРАЦИЯ УНИКАЛЬНОГО PNR ДЛЯ {entity_label}")
        for _ in range(100):
            auto_pnr = generate_pnr(PNR_LENGTH)
            if not db.query(Movie.id).filter(Movie.pnr == auto_pnr).first():
                break

        print(f"Сгенерирован уникальный PNR: \033[1;32m{auto_pnr}\033[0m")
        pnr_choice = input(
            f"Использовать этот PNR? (Enter для '{auto_pnr}' или введите свой): "
        ).strip().upper()

        if not pnr_choice:
            pnr = auto_pnr
        else:
            if not is_valid_pnr(pnr_choice):
                print(f"  [X] Ошибка: PNR должен состоять ровно из 6 символов ({PNR_ALPHABET})")
                return
            if db.query(Movie.id).filter(Movie.pnr == pnr_choice).first():
                print(f"  [X] Ошибка: запись с PNR '{pnr_choice}' уже существует в БД!")
                return
            pnr = pnr_choice

        print(f"  [OK] Закреплен PNR: \033[1;32m{pnr}\033[0m")

        # ----------------------------------------------------------------------
        # ШАГ 2-4. Выбор исходного видеофайла (фильма или 1-й серии сериала)
        # ----------------------------------------------------------------------
        first_ep_season = 1
        first_ep_number = 1
        first_ep_title = None

        if is_series:
            print("\n[Шаг 2/6] ЗАГРУЗКА ПЕРВОЙ СЕРИИ СЕРИАЛА")
            s_in = input("Номер сезона первой серии [1]: ").strip() or "1"
            e_in = input("Номер первой серии [1]: ").strip() or "1"
            first_ep_season = int(s_in) if s_in.isdigit() and int(s_in) >= 1 else 1
            first_ep_number = int(e_in) if e_in.isdigit() and int(e_in) >= 1 else 1
            ep_t_in = input("Название первой серии (опционально) [Enter для пропуска]: ").strip()
            first_ep_title = ep_t_in or None
            parsed = _prompt_video_and_parse(f"Укажите путь к видеофайлу серии S{first_ep_season:02d}E{first_ep_number:02d}: ")
        else:
            print("\n[Шаг 2/6] ВЫБОР ИСХОДНОГО ВИДЕОФАЙЛА")
            parsed = _prompt_video_and_parse("Укажите путь к видеофайлу (или перетащите файл сюда): ")

        if not parsed:
            print("  Отмена добавления.")
            return
        source_video, duration, quality = parsed

        print(f"\n[Шаг 4/6] ПЕРЕМЕЩЕНИЕ ВИДЕОФАЙЛА В ХРАНИЛИЩЕ")
        if is_series:
            video_filename = f"{pnr}_s{first_ep_season:02d}e{first_ep_number:02d}.mp4"
        else:
            video_filename = f"{pnr}.mp4"
        dest_video = VIDEO_STORAGE_DIR / video_filename
        _move_video_to_storage(source_video, dest_video)
        movie_page_url = f"/movie/video/{video_filename}"

        # ----------------------------------------------------------------------
        # ШАГ 5. Ручной ввод оставшихся данных (название, описание, баннеры, категория, слайдер)
        # ----------------------------------------------------------------------
        print("\n[Шаг 5/6] РУЧНОЙ ВВОД ОСТАВШИХСЯ ДАННЫХ")
        # Предлагаем имя файла без расширения как подсказку для названия
        default_title = source_video.stem.replace(".", " ").replace("_", " ").title()
        title = prompt_non_empty("Название фильма (title)", default=default_title)
        description = prompt_non_empty("Описание фильма (description)")
        plot_input = input("Сюжет фильма (plot) [Enter для пропуска или если совпадает с описанием]: ").strip()
        plot = plot_input if plot_input else None

        print("\nМедиафайлы оформления (постер, промо-баннеры, логотип, трейлер):")
        raw_poster = prompt_non_empty(
            "Путь/файл постера (~2:3, верт.)",
            default="/images/error_items/error_items-img/bochflix-test-img-2.jpg",
        )
        poster_url = process_media_file(raw_poster, "posters", pnr, "poster", default_ext=".webp")

        raw_desktop = prompt_non_empty(
            "Путь/файл баннера для Desktop 16:9",
            default="/images/error_items/error_items-img/bochflix-test-img.png",
        )
        banner_desktop_url = process_media_file(raw_desktop, "banners", pnr, "desktop", default_ext=".webp")

        raw_mobile = prompt_non_empty(
            "Путь/файл баннера для Mobile 1.2:1 (~6:5)",
            default="/images/error_items/error_items-img/bochflix-test-img-3.jpg",
        )
        banner_mobile_url = process_media_file(raw_mobile, "banners", pnr, "mobile", default_ext=".webp")

        # Логотип фильма (паттерн <PNR>_logo.<ext> в media/logos/)
        raw_logo = input("Путь к файлу логотипа фильма (или перетащите файл) [Enter для пропуска]: ").strip()
        logo_url = process_media_file(raw_logo, "logos", pnr, "logo", default_ext=".webp")

        # Трейлер фильма (паттерн <PNR>_trailer.<ext> в media/trailers/)
        raw_trailer = input("Путь к видеофайлу трейлера (или перетащите файл) [Enter для пропуска]: ").strip()
        trailer_url = process_media_file(raw_trailer, "trailers", pnr, "trailer", default_ext=".mp4")

        # Выбор категорий (Many-to-Many)
        selected_categories = select_categories_interactive(db)
        category_ids = [c.id for c in selected_categories]
        category_names = ", ".join(c.name for c in selected_categories)
        primary_cat_id = category_ids[0] if category_ids else None

        # Флаг показа в главном промо-слайдере
        hero_choice = input("\nПоказывать в главном промо-слайдере (is_hero_banner)? (y/n) [n]: ").strip().lower()
        is_hero_banner = hero_choice in ("y", "yes", "д", "да", "1", "+")

        # Единая категория / статус фильма (category_tag)
        has_new_pop = any(c.slug == "new-popular" for c in selected_categories)
        tag_default = "4" if has_new_pop else "1"
        print("\n--- СТАТУС / КАТЕГОРИЯ ФИЛЬМА (category_tag) ---")
        print("  1) Обычный фильм (none)")
        print("  2) Новинка (new)")
        print("  3) Популярное (popular)")
        print("  4) Новое и популярное (new_popular)")
        tag_choice = input(f"Выберите статус (1-4) [{tag_default}]: ").strip() or tag_default
        tag_map = {
            "1": "none",
            "2": "new",
            "3": "popular",
            "4": "new_popular",
            "none": "none",
            "обычный": "none",
            "new": "new",
            "новинка": "new",
            "новая": "new",
            "popular": "popular",
            "популярное": "popular",
            "популярная": "popular",
            "new_popular": "new_popular",
            "обе": "new_popular",
            "новое и популярное": "new_popular",
        }
        category_tag = tag_map.get(tag_choice.lower(), "none")

        # Автоподтягивание рейтинга и года через OMDb API (IMDb) или ручной ввод
        imdb_id, rating, year, rating_updated_at, rating_manual = _prompt_imdb_and_rating(
            default_query=title,
            is_series=is_series,
        )

        # ----------------------------------------------------------------------
        # ШАГ 6. Предпоказ и сохранение в БД
        # ----------------------------------------------------------------------
        print("\n" + "=" * 74)
        print("                  ПРЕДПРОСМОТР КАРТОЧКИ ФИЛЬМА")
        print("=" * 74)
        print(f" PNR:                     \033[1;32m{pnr}\033[0m")
        print(f" Название:                \033[1m{title}\033[0m")
        print(f" Категории (Many-to-Many): \033[1;34m{category_names}\033[0m (IDs: {category_ids})")
        print(f" В промо-слайдере:        \033[1m{'ДА (is_hero_banner = True)' if is_hero_banner else 'НЕТ'}\033[0m")
        print(f" Статус (category_tag):   \033[1;33m{category_tag}\033[0m")
        print(f" Длительность:            \033[1;32m{duration}\033[0m")
        print(f" Качество/Разрешение:     \033[1;33m{quality}\033[0m")
        print(f" Описание:                {description}")
        print(f" Сюжет:                   {plot or '— не указан —'}")
        print("-" * 74)
        print(f" Видеофайл (Nginx):       {movie_page_url}  (media/video/{pnr}.mp4)")
        print(f" Постер (2:3):            {poster_url}")
        print(f" Баннер Desktop (16:9):   {banner_desktop_url}")
        print(f" Баннер Mobile (1.2:1):   {banner_mobile_url}")
        print(f" Логотип фильма:          {logo_url or '— не указан (будет текстовый заголовок) —'}")
        print(f" Трейлер фильма:          {trailer_url or '— не указан —'}")
        print("-" * 74)
        print(f" IMDb ID:                 {imdb_id or '— не привязан —'}")
        print(f" Год выпуска:             {year if year is not None else 'NULL'}")
        print(f" Рейтинг:                 {rating if rating is not None else 'NULL'}")
        print("=" * 74)

        confirm = input("\nСохранить фильм в БД? (y/n) [y]: ").strip().lower()
        if confirm in ("y", "yes", "д", "да", ""):
            # ------------------------------------------------------------------
            # Автоматическая проверка и склейка (переформирование) видео перед БД
            # ------------------------------------------------------------------
            video_ready = check_and_remux_video(dest_video)
            if not video_ready:
                print("\n\033[1;31m[-] ОШИБКА: Запись фильма в базу данных отменена из-за сбоя обработки видеофайла!\033[0m\n")
                return

            # Проверяем локальный трейлер при наличии
            if trailer_url and trailer_url.startswith("/media/trailers/"):
                local_trailer = BASE_DIR / trailer_url.lstrip("/")
                if local_trailer.is_file() and local_trailer.suffix.lower() == ".mp4":
                    check_and_remux_video(local_trailer)

            category_ids_str = ",".join(str(c.id) for c in selected_categories)
            new_movie = Movie(
                pnr=pnr,
                title=title,
                description=description,
                plot=plot,
                duration=duration,
                quality=quality,
                poster_url=poster_url,
                banner=banner_desktop_url,
                mobile_poster=banner_mobile_url,
                banner_desktop_url=banner_desktop_url,
                banner_mobile_url=banner_mobile_url,
                movie_page_url=movie_page_url,
                category_ids=category_ids_str,
                is_hero_banner=is_hero_banner,
                is_series=is_series,
                category_tag=category_tag,
                rating=rating,
                year=year,
                imdb_id=imdb_id,
                rating_updated_at=rating_updated_at,
                rating_manual=rating_manual,
                logo_url=logo_url,
                trailer=trailer_url,
                trailer_url=trailer_url,
            )
            db.add(new_movie)
            db.commit()
            db.refresh(new_movie)

            if is_series:
                first_ep = Episode(
                    movie_id=new_movie.id,
                    season=first_ep_season,
                    episode=first_ep_number,
                    title=first_ep_title,
                    duration=duration,
                    quality=quality,
                    video_url=movie_page_url,
                )
                db.add(first_ep)
                db.commit()
                print(f"\n\033[1;32m[+] УСПЕШНО!\033[0m Сериал '{title}' (PNR: \033[1;32m{new_movie.pnr}\033[0m) и серия S{first_ep_season:02d}E{first_ep_number:02d} сохранены в БД!")

                next_season = first_ep_season
                next_episode = first_ep_number + 1
                while True:
                    more = input("\nХотите загрузить ещё одну серию? (y/n) [y]: ").strip().lower()
                    if more in ("n", "no", "н", "нет"):
                        print("\n[+] Загрузка сериала завершена. Вы сможете догрузить серии позже через меню.\n")
                        break
                    saved_ep = _prompt_and_save_single_episode(db, new_movie, default_season=next_season, default_episode=next_episode)
                    if saved_ep:
                        next_season = saved_ep.season
                        next_episode = saved_ep.episode + 1
            else:
                print(f"\n\033[1;32m[+] УСПЕШНО!\033[0m Фильм '{title}' сохранен в базу с PNR: \033[1;32m{new_movie.pnr}\033[0m!\n")
        else:
            print("\n[-] Сохранение отменено. Запись НЕ была добавлена в базу данных.\n")

    finally:
        db.close()


def list_movies():
    """Выводит список всех фильмов из базы данных с категориями, статусом промо-слайдера, логотипом и трейлером."""
    init_db()
    db = SessionLocal()
    try:
        movies = db.query(Movie).order_by(Movie.id.asc()).all()
        if not movies:
            print("\n[!] База данных пуста. Фильмы еще не добавлены.")
            return

        cats_lookup = {c.id: c.name for c in db.query(Category).all()}

        print(f"\nВсего записей в БД: {len(movies)}")
        print("-" * 150)
        print(f"{'ID':<4} | {'PNR':<8} | {'ТИП':<11} | {'КАТЕГОРИИ':<18} | {'СЛАЙДЕР':<8} | {'СТАТУС':<12} | {'КАЧЕСТВО':<10} | {'НАЗВАНИЕ'}")
        print("-" * 150)
        for m in movies:
            cat_ids = m.parsed_category_ids
            cats = ", ".join(cats_lookup[cid] for cid in cat_ids if cid in cats_lookup) if cat_ids else "— БЕЗ КАТ. —"
            hero = "ДА" if m.is_hero_banner else "нет"
            status_tag = m.category_tag or "none"
            kind = f"СЕРИАЛ({len(m.episodes or [])})" if m.is_series else "ФИЛЬМ"
            print(f"{m.id:<4} | {m.pnr:<8} | {kind:<11} | {cats[:16]:<18} | {hero:<8} | {status_tag:<12} | {m.quality[:8]:<10} | {m.title}")
        print("-" * 150 + "\n")
    finally:
        db.close()


def list_categories():
    """Выводит список всех категорий и число фильмов в них."""
    init_db()
    db = SessionLocal()
    try:
        categories = db.query(Category).order_by(Category.id.asc()).all()
        movies = db.query(Movie).all()

        counts = {}
        for m in movies:
            for cid in m.parsed_category_ids:
                counts[cid] = counts.get(cid, 0) + 1

        print(f"\nВсего категорий: {len(categories)}")
        print("-" * 55)
        print(f"{'ID':<4} | {'НАЗВАНИЕ':<20} | {'SLUG':<16} | {'ФИЛЬМОВ'}")
        print("-" * 55)
        for c in categories:
            cnt = counts.get(c.id, 0)
            print(f"{c.id:<4} | {c.name[:18]:<20} | {(c.slug or '')[:14]:<16} | {cnt}")
        print("-" * 55 + "\n")
    finally:
        db.close()


def show_movie(pnr: str):
    """Показывает подробные данные одного фильма по PNR, включая Nginx-пути к медиафайлам."""
    init_db()
    db = SessionLocal()
    try:
        clean_pnr = pnr.strip().upper()
        movie = db.query(Movie).filter(Movie.pnr == clean_pnr).first()
        if not movie:
            print(f"\n[X] Фильм с PNR '{clean_pnr}' не найден в БД.\n")
            return

        cats_lookup = {c.id: c for c in db.query(Category).all()}
        data = movie.to_dict(cats_lookup)

        print("\n" + "=" * 74)
        print(f" ДЕТАЛИ ФИЛЬМА [{movie.pnr}] — \033[1m{movie.title}\033[0m")
        print("=" * 74)
        print(f" ID:                     {movie.id}")
        print(f" PNR:                    \033[1;32m{movie.pnr}\033[0m")
        print(f" Название:               {movie.title}")
        print(f" Длительность:           {movie.duration}")
        print(f" Качество/Разрешение:    {movie.quality}")
        print(f" Год выпуска:            {movie.year if movie.year is not None else 'NULL'}")
        print(f" Рейтинг:                {movie.rating if movie.rating is not None else 'NULL'}")
        print(f" IMDb ID:                {movie.imdb_id or '— не привязан —'}")
        print(f" Обновление рейтинга:    {movie.rating_updated_at or '— никогда —'} (ручной: {'да' if movie.rating_manual else 'нет'})")
        if movie.rating_last_error:
            print(f" Ошибка синхр. рейтинга: \033[1;33m{movie.rating_last_error}\033[0m")
        print(f" Статус (category_tag):  \033[1;33m{movie.category_tag}\033[0m")
        print(f" В промо-слайдере:       {'ДА (is_hero_banner = True)' if movie.is_hero_banner else 'нет'}")
        print(f" Категории:              {', '.join(data.get('category_names') or [])} (IDs: {movie.parsed_category_ids})")
        print("-" * 74)
        print(f" Описание:               {movie.description}")
        print(f" Сюжет (plot):           {movie.plot or '— совпадает с описанием / не указан —'}")
        print("-" * 74)
        print(" Медиафайлы (Nginx веб-пути):")
        print(f"  Видеофайл:             {movie.movie_page_url}")
        print(f"  Постер (2:3):          {movie.poster_url}")
        print(f"  Баннер Desktop:        {movie.banner}")
        print(f"  Баннер Mobile:         {movie.mobile_poster}")
        print(f"  Логотип:               {movie.logo_url or '— не указан —'}")
        print(f"  Трейлер:               {movie.trailer or '— не указан —'}")
        if movie.is_series:
            eps = sorted(movie.episodes or [], key=lambda e: (e.season, e.episode))
            print("-" * 74)
            print(f" Серии сериала ({len(eps)}):")
            for ep in eps:
                t_part = f" — {ep.title}" if ep.title else ""
                print(f"  S{ep.season:02d}E{ep.episode:02d}{t_part} ({ep.duration}, {ep.quality}) -> {ep.video_url}")
        short_rows = _fetch_shorts_for_movie_id(movie.id)
        if short_rows:
            print("-" * 74)
            print(f" Кино-shorts ({len(short_rows)}):")
            for sr in short_rows:
                print(f"  #{sr['shorts_id']} -> {sr['shorts_path']} ({sr['created_at']})")
        print("=" * 74 + "\n")
    finally:
        db.close()


def update_movie_media_interactive(pnr: Optional[str] = None):
    """Интерактивное обновление/добавление логотипа, трейлера или постеров для существующего фильма."""
    init_db()
    db = SessionLocal()
    try:
        if not pnr:
            pnr = input("Введите 6-значный PNR фильма для редактирования: ").strip().upper()
        clean_pnr = pnr.strip().upper()
        movie = db.query(Movie).filter(Movie.pnr == clean_pnr).first()
        if not movie:
            print(f"\n[X] Фильм с PNR '{clean_pnr}' не найден в БД.\n")
            return

        print("\n" + "=" * 74)
        print(f" РЕДАКТИРОВАНИЕ МЕДИАФАЙЛОВ ДЛЯ: \033[1m{movie.title}\033[0m [{movie.pnr}]")
        print("=" * 74)
        print(f"  Текущий логотип:  {movie.logo_url or '— отсутствует —'}")
        print(f"  Текущий трейлер:  {movie.trailer or '— отсутствует —'}")
        print(f"  Текущий постер:   {movie.poster_url or '— отсутствует —'}")
        print(f"  Десктоп баннер:   {movie.banner or '— отсутствует —'}")
        print(f"  Мобильный баннер: {movie.mobile_poster or '— отсутствует —'}")
        print("-" * 74)
        print("  (Оставьте поле пустым [Enter], чтобы сохранить текущее значение)")

        new_logo_raw = input("\nНовый файл логотипа (<PNR>_logo) [Enter для пропуска]: ").strip()
        if new_logo_raw:
            movie.logo_url = process_media_file(new_logo_raw, "logos", movie.pnr, "logo", default_ext=".webp")

        new_trailer_raw = input("Новый файл трейлера (<PNR>_trailer) [Enter для пропуска]: ").strip()
        if new_trailer_raw:
            new_tr = process_media_file(new_trailer_raw, "trailers", movie.pnr, "trailer", default_ext=".mp4")
            movie.trailer = new_tr
            movie.trailer_url = new_tr

        new_poster_raw = input("Новый файл постера (<PNR>_poster) [Enter для пропуска]: ").strip()
        if new_poster_raw:
            movie.poster_url = process_media_file(new_poster_raw, "posters", movie.pnr, "poster", default_ext=".webp")

        new_desk_raw = input("Новый баннер Desktop (<PNR>_desktop) [Enter для пропуска]: ").strip()
        if new_desk_raw:
            new_b = process_media_file(new_desk_raw, "banners", movie.pnr, "desktop", default_ext=".webp")
            movie.banner = new_b
            movie.banner_desktop_url = new_b

        new_mob_raw = input("Новый баннер Mobile (<PNR>_mobile) [Enter для пропуска]: ").strip()
        if new_mob_raw:
            new_mb = process_media_file(new_mob_raw, "banners", movie.pnr, "mobile", default_ext=".webp")
            movie.mobile_poster = new_mb
            movie.banner_mobile_url = new_mb

        db.commit()
        db.refresh(movie)
        print(f"\n\033[1;32m[+] УСПЕШНО!\033[0m Медиафайлы фильма [{movie.pnr}] обновлены в БД!\n")
    finally:
        db.close()


def delete_movie_by_pnr(pnr: str):
    """Удаляет фильм из базы данных по PNR с подтверждением и опциональным удалением связанных медиафайлов."""
    init_db()
    db = SessionLocal()
    try:
        clean_pnr = pnr.strip().upper()
        movie = db.query(Movie).filter(Movie.pnr == clean_pnr).first()
        if not movie:
            print(f"\n[X] Фильм с PNR '{clean_pnr}' не найден в БД.\n")
            return

        confirm = input(f"Удалить фильм '{movie.title}' (PNR: {clean_pnr}) из базы данных? (y/n): ").strip().lower()
        if confirm in ("y", "yes", "д", "да"):
            movie_id_to_clean = movie.id
            attached_shorts = _fetch_shorts_for_movie_id(movie_id_to_clean)
            db.delete(movie)
            db.commit()
            if attached_shorts:
                auth_cfg = get_auth_settings()
                cleanup_deleted_shorts_user_data(auth_cfg, [int(s["shorts_id"]) for s in attached_shorts])
                invalidate_shorts_feed_cache(auth_cfg)
            print(f"\n[+] Фильм '{movie.title}' (PNR: {clean_pnr}) успешно удален из базы.")

            del_files = input("Удалить связанные медиафайлы с диска (видео, шортсы, постер, баннеры, логотип, трейлер)? (y/n) [n]: ").strip().lower()
            if del_files in ("y", "yes", "д", "да"):
                deleted_count = 0
                for subdir in ("video", "posters", "banners", "logos", "trailers"):
                    folder = BASE_DIR / "media" / subdir
                    if folder.is_dir():
                        for f in folder.glob(f"{clean_pnr}*"):
                            try:
                                f.unlink()
                                print(f"  [-] Удален файл: media/{subdir}/{f.name}")
                                deleted_count += 1
                            except Exception as e:
                                print(f"  [!] Не удалось удалить {f}: {e}")
                shorts_folder = get_media_dir() / "shorts"
                for sr in attached_shorts:
                    rel_name = str(sr["shorts_path"]).removeprefix("/media/shorts/")
                    sf = (shorts_folder / rel_name).resolve()
                    if sf.is_file() and sf.is_relative_to(shorts_folder.resolve()):
                        try:
                            sf.unlink()
                            print(f"  [-] Удален шортс: media/shorts/{sf.name}")
                            deleted_count += 1
                        except Exception as e:
                            print(f"  [!] Не удалось удалить {sf}: {e}")
                print(f"  Удалено связанных файлов: {deleted_count}\n")
            else:
                print("  Медиафайлы на диске сохранены.\n")
        else:
            print("\n[-] Удаление отменено.\n")
    finally:
        db.close()


def manage_category_icon():
    """Интерактивное назначение/изменение иконки для категории."""
    init_db()
    db = SessionLocal()
    try:
        categories = db.query(Category).order_by(Category.id.asc()).all()
        if not categories:
            print("\n[!] Категории не найдены в базе данных.")
            return

        print("\n" + "=" * 70)
        print("          НАСТРОЙКА ИКОНОК КАТЕГОРИЙ КАТАЛОГА")
        print("=" * 70)
        for cat in categories:
            icon_status = cat.icon_path if cat.icon_path else f"{cat.icon_url} (дефолт)"
            print(f"  {cat.id:<2}) {cat.name:<18} (slug: {cat.slug:<14}) -> [{icon_status}]")

        print("\nПодсказка:")
        print("  - Можно перетащить файл иконки (.svg, .png) сюда мышкой из Finder")
        print("  - Можно ввести локальный путь к файлу (например /Users/.../icon.svg)")
        print("  - Можно ввести имя стандартной иконки (catalog.svg, popular.svg, favorites.svg и т.д.)")
        print("  - Нажмите Enter или введите 'default' для сброса на дефолтную иконку")

        cat_id_input = input("\nВведите ID категории для изменения иконки (или 'q' для выхода): ").strip()
        if cat_id_input.lower() in ("q", "quit", "exit", ""):
            return
        if not cat_id_input.isdigit():
            print("  [!] Некорректный ID категории.")
            return

        target_cat = db.query(Category).filter(Category.id == int(cat_id_input)).first()
        if not target_cat:
            print(f"  [X] Категория с ID {cat_id_input} не найдена в базе данных.")
            return

        raw_icon = input(f"Путь к иконке для '{target_cat.name}' [Enter для дефолтной]: ").strip()
        if not raw_icon or raw_icon.lower() in ("default", "дефолт", "none", "null"):
            target_cat.icon_path = None
            db.commit()
            print(f"\n  [OK] Для категории '{target_cat.name}' установлена дефолтная иконка ({target_cat.icon_url})\n")
            return

        clean_icon_url = process_icon_file(raw_icon, target_cat.slug)
        target_cat.icon_path = clean_icon_url
        db.commit()
        db.refresh(target_cat)
        print(f"\n  \033[1;32m[+] УСПЕШНО!\033[0m Для категории '{target_cat.name}' закреплена иконка:")
        print(f"      Публичный URL: \033[1;32m{target_cat.icon_url}\033[0m")
        print(f"      Сохранено в БД: {target_cat.icon_path}\n")
    finally:
        db.close()


def sync_ratings_cli(force: bool = False, pnr: Optional[str] = None) -> None:
    """Синхронизирует рейтинги фильмов и сериалов через OMDb API."""
    init_db()
    if not settings.OMDB_API_KEY.strip():
        print("\n[!] OMDB_API_KEY не задан в .env — добавьте OMDB_API_KEY=<ваш_ключ> для синхронизации.\n")
        return

    db = SessionLocal()
    try:
        stats = sync_stale_ratings(db, force=force, pnr=pnr)
        print(
            f"\n[+] Синхронизация рейтингов завершена: "
            f"всего={stats['total']}, обновлено={stats['updated']}, "
            f"ошибок={stats['failed']}, пропущено={stats['skipped']}\n"
        )
    finally:
        db.close()


def set_imdb_id_cli(pnr: str, raw_imdb: str) -> None:
    """Привязывает IMDb ID к существующей записи и сразу пытается подтянуть рейтинг."""
    init_db()
    clean_id = extract_imdb_id(raw_imdb)
    if not clean_id:
        print(f"\n[X] Некорректный IMDb ID: '{raw_imdb}'. Ожидается формат 'tt0468569' или ссылка IMDb.\n")
        return

    db = SessionLocal()
    try:
        clean_pnr = pnr.strip().upper()
        movie = db.query(Movie).filter(Movie.pnr == clean_pnr).first()
        if not movie:
            print(f"\n[X] Фильм/сериал с PNR '{clean_pnr}' не найден.\n")
            return

        movie.imdb_id = clean_id
        movie.rating_manual = False
        db.commit()
        print(f"\n[+] Для '{movie.title}' [{movie.pnr}] сохранён IMDb ID: {clean_id}")

        if settings.OMDB_API_KEY.strip():
            status = sync_movie_rating(db, movie)
            db.refresh(movie)
            if status == "updated":
                print(f"[+] Обновлено из OMDb: рейтинг={movie.rating}, год={movie.year}\n")
            else:
                print(
                    f"[!] Не удалось сразу обновить рейтинг ({movie.rating_last_error}). "
                    f"Старые данные сохранены (rating={movie.rating}, year={movie.year}).\n"
                )
        else:
            print("[i] OMDB_API_KEY не задан в .env — рейтинг подтянется после указания ключа.\n")
    finally:
        db.close()


def manage_ratings_interactive() -> None:
    """Интерактивное меню управления IMDb ID и синхронизацией рейтингов."""
    init_db()
    print("\n--- УПРАВЛЕНИЕ РЕЙТИНГАМИ (OMDb / IMDb) ---")
    print("  1) Обновить устаревшие рейтинги (старше 24 ч)")
    print("  2) Принудительно обновить все рейтинги с привязанным IMDb ID")
    print("  3) Привязать IMDb ID к существующему фильму/сериалу по PNR")
    print("  0) Назад")
    sub = input("Ваш выбор: ").strip()
    if sub == "1":
        sync_ratings_cli(force=False)
    elif sub == "2":
        sync_ratings_cli(force=True)
    elif sub == "3":
        pnr = input("Введите 6-значный PNR: ").strip().upper()
        if not pnr:
            return
        db = SessionLocal()
        try:
            movie = db.query(Movie).filter(Movie.pnr == pnr).first()
            if not movie:
                print(f"\n[X] Фильм/сериал с PNR '{pnr}' не найден.\n")
                return
            print(f"Выбран: {movie.title} [{movie.pnr}] (текущий рейтинг={movie.rating}, год={movie.year}, imdb_id={movie.imdb_id})")
            imdb_id, rating, year, updated_at, rating_manual = _prompt_imdb_and_rating(
                default_query=movie.title,
                is_series=bool(movie.is_series),
            )
            if imdb_id:
                movie.imdb_id = imdb_id
            if rating is not None:
                movie.rating = rating
            if year is not None:
                movie.year = year
            if updated_at:
                movie.rating_updated_at = updated_at
                movie.rating_last_error = None
            movie.rating_manual = rating_manual
            db.commit()
            print(f"\n[+] Обновлено: imdb_id={movie.imdb_id}, rating={movie.rating}, year={movie.year}, manual={movie.rating_manual}\n")
        finally:
            db.close()


# ==============================================================================
# УПРАВЛЕНИЕ И ВЫГРУЗКА КИНО-SHORTS (выбор фильма по PNR + монолитный MP4)
# ==============================================================================

_SHORT_SEQ_RE = re.compile(r"^([1-9]\d*)_(\d+)\.mp4$", re.IGNORECASE)


def _fetch_shorts_counts_by_movie() -> Dict[int, int]:
    """Возвращает словарь movie_id -> количество зарегистрированных шортсов."""
    auth_cfg = get_auth_settings()
    movies_db = Path(auth_cfg.MOVIES_DB_PATH)
    if not movies_db.is_file():
        return {}
    counts: Dict[int, int] = {}
    with open_connection(movies_db, auth_cfg.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as conn:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='Shorts' LIMIT 1"
        ).fetchone()
        if has_tbl is None:
            return {}
        for row in conn.execute("SELECT movie_id, COUNT(*) AS cnt FROM Shorts GROUP BY movie_id").fetchall():
            counts[int(row["movie_id"])] = int(row["cnt"] or 0)
    return counts


def _fetch_shorts_for_movie_id(movie_id: int) -> List[Dict[str, Any]]:
    """Возвращает список шортсов указанного фильма из таблицы Shorts."""
    auth_cfg = get_auth_settings()
    movies_db = Path(auth_cfg.MOVIES_DB_PATH)
    if not movies_db.is_file():
        return []
    with open_connection(movies_db, auth_cfg.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as conn:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='Shorts' LIMIT 1"
        ).fetchone()
        if has_tbl is None:
            return []
        rows = conn.execute(
            "SELECT shorts_id, movie_id, shorts_path, created_at FROM Shorts WHERE movie_id = ? ORDER BY shorts_id ASC",
            (int(movie_id),),
        ).fetchall()
        return [dict(r) for r in rows]


def _next_short_filename(movie_id: int, shorts_dir: Path, movies_db_path: Path, busy_timeout_ms: int) -> Tuple[str, str]:
    """Подбирает следующий свободный номер `{movie_id}_{N}.mp4` по диску и таблице Shorts."""
    max_seq = 0
    if shorts_dir.is_dir():
        for entry in shorts_dir.iterdir():
            if not entry.is_file():
                continue
            m = _SHORT_SEQ_RE.match(entry.name)
            if m and int(m.group(1)) == int(movie_id):
                max_seq = max(max_seq, int(m.group(2)))

    if movies_db_path.is_file():
        with open_connection(movies_db_path, busy_timeout_ms, readonly=True) as conn:
            has_tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='Shorts' LIMIT 1"
            ).fetchone()
            if has_tbl is not None:
                for row in conn.execute(
                    "SELECT shorts_path FROM Shorts WHERE movie_id = ?",
                    (int(movie_id),),
                ).fetchall():
                    fname = Path(str(row["shorts_path"])).name
                    m = _SHORT_SEQ_RE.match(fname)
                    if m and int(m.group(1)) == int(movie_id):
                        max_seq = max(max_seq, int(m.group(2)))

    next_seq = max_seq + 1
    filename = f"{int(movie_id)}_{next_seq}.mp4"
    return filename, f"/media/shorts/{filename}"


def upload_short_for_pnr(
    pnr: str,
    source_video: Path,
    *,
    media_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Выгружает видеофайл шортса для фильма по его PNR:
      1. Находит фильм по PNR в БД;
      2. Конвертирует/перепаковывает видео в монолитный faststart MP4 в media/shorts/{movie_id}_{N}.mp4;
      3. Регистрирует запись в таблице Shorts и сбрасывает кэш ленты.
    Возвращает словарь созданной карточки шорта.
    """
    auth_cfg = get_auth_settings()
    init_shorts_db(auth_cfg)

    clean_pnr = pnr.strip().upper()
    src = Path(source_video).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Видеофайл не найден: {src}")

    movies_db = Path(auth_cfg.MOVIES_DB_PATH).resolve()
    with open_connection(movies_db, auth_cfg.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as conn:
        mrow = conn.execute(
            "SELECT id, pnr, title FROM movies WHERE UPPER(pnr) = ? LIMIT 1",
            (clean_pnr,),
        ).fetchone()
    if mrow is None:
        raise LookupError(f"Фильм/сериал с PNR '{clean_pnr}' не найден в БД.")

    movie_id = int(mrow["id"])
    resolved_media = (media_dir or get_media_dir()).resolve()
    shorts_dir = resolved_media / "shorts"
    shorts_dir.mkdir(parents=True, exist_ok=True)

    filename, web_path = _next_short_filename(movie_id, shorts_dir, movies_db, auth_cfg.SQLITE_BUSY_TIMEOUT_MS)
    dest_mp4 = (shorts_dir / filename).resolve()

    ok = ensure_monolithic_mp4(src, dest_mp4)
    if not ok or not dest_mp4.is_file():
        raise RuntimeError(f"Не удалось преобразовать '{src.name}' в монолитный faststart MP4.")

    is_frag, has_faststart = is_fragmented_mp4(dest_mp4)
    if is_frag or not has_faststart:
        try:
            dest_mp4.unlink()
        except OSError:
            pass
        raise RuntimeError(f"Результирующий файл '{dest_mp4.name}' не прошёл проверку монолитного MP4 (faststart).")

    try:
        card = admin_create_short(auth_cfg, movie_id, web_path, media_dir=resolved_media)
    except Exception:
        try:
            dest_mp4.unlink()
        except OSError:
            pass
        raise

    return card


def upload_shorts_interactive(pnr: Optional[str] = None, video_paths: Optional[List[str]] = None) -> None:
    """Интерактивная (и CLI) выгрузка шортсов к фильму по PNR с конвертацией в монолитный MP4."""
    init_db()
    auth_cfg = get_auth_settings()
    init_shorts_db(auth_cfg)

    db = SessionLocal()
    try:
        movies = db.query(Movie).order_by(Movie.id.asc()).all()
        if not movies:
            print("\n[!] В базе данных пока нет фильмов. Сначала добавьте фильм через пункт 1.\n")
            return

        shorts_counts = _fetch_shorts_counts_by_movie()
        movie: Optional[Movie] = None

        if pnr:
            clean_pnr = pnr.strip().upper()
            movie = db.query(Movie).filter(Movie.pnr == clean_pnr).first()
            if not movie:
                print(f"\n[X] Фильм/сериал с PNR '{clean_pnr}' не найден в БД.\n")
                return
        else:
            print("\n" + "=" * 78)
            print("        ВЫГРУЗКА КИНО-SHORTS (ВЫБОР ФИЛЬМА ПО PNR -> МОНОЛИТНЫЙ MP4)")
            print("=" * 78)
            print(f"{'PNR':<8} | {'ID':<4} | {'ШОРТСОВ':<8} | {'ТИП':<8} | {'НАЗВАНИЕ'}")
            print("-" * 78)
            for m in movies:
                cnt = shorts_counts.get(m.id, 0)
                kind = "Сериал" if m.is_series else "Фильм"
                print(f"{m.pnr:<8} | {m.id:<4} | {cnt:<8} | {kind:<8} | {m.title}")
            print("-" * 78)

            while True:
                raw_pnr = input("\nВведите 6-значный PNR фильма (или 'q' для отмены): ").strip().upper()
                if not raw_pnr or raw_pnr in ("Q", "QUIT", "EXIT", "0"):
                    print("[-] Выгрузка шортсов отменена.\n")
                    return
                movie = db.query(Movie).filter(Movie.pnr == raw_pnr).first()
                if movie:
                    break
                print(f"  [X] Фильм с PNR '{raw_pnr}' не найден. Проверьте код из таблицы выше.")

        assert movie is not None
        existing_cnt = shorts_counts.get(movie.id, 0)
        print(
            f"\n[OK] Выбран фильм: \033[1m{movie.title}\033[0m "
            f"[PNR: \033[1;32m{movie.pnr}\033[0m, ID: {movie.id}, уже загружено шортсов: {existing_cnt}]"
        )

        # Неинтерактивный пакетный режим: пути переданы аргументами CLI
        if video_paths:
            uploaded = 0
            for raw_p in video_paths:
                src = Path(clean_input_path(raw_p)).expanduser().resolve()
                try:
                    card = upload_short_for_pnr(movie.pnr, src)
                    size_mb = (get_media_dir() / "shorts" / Path(card["video_url"]).name).stat().st_size / (1024 * 1024)
                    print(
                        f"  \033[1;32m[+] Выгружен шортс #{card['shorts_id']}:\033[0m "
                        f"{card['video_url']} ({size_mb:.2f} МБ, монолитный faststart MP4)"
                    )
                    uploaded += 1
                except Exception as exc:
                    print(f"  [X] Ошибка для '{raw_p}': {exc}")
            print(f"\n[+] Готово. Выгружено шортсов: {uploaded}/{len(video_paths)}.\n")
            return

        # Интерактивный режим (поддерживает добавление нескольких шортсов подряд)
        while True:
            raw_video = input("\nУкажите путь к видеофайлу шортса (или перетащите из Finder, 'q' — выход): ").strip()
            if not raw_video or raw_video.lower() in ("q", "quit", "exit"):
                print("\n[+] Выгрузка шортсов завершена.\n")
                break

            src_path = Path(clean_input_path(raw_video)).expanduser().resolve()
            if not src_path.is_file():
                print(f"  [X] Файл не найден: {src_path}")
                continue

            try:
                meta = extract_video_metadata(src_path)
                w, h = int(meta.get("width") or 0), int(meta.get("height") or 0)
                print(
                    f"  [*] Обнаружено видео: {w}x{h}, "
                    f"{meta.get('duration_seconds', 0)} сек, "
                    f"{meta.get('file_size_bytes', 0) / (1024 * 1024):.2f} МБ"
                )
                if w > 0 and h > 0 and w > h:
                    print("  [i] Видео горизонтальное — плеер Shorts корректно отобразит его в чёрной рамке 9:16.")
            except Exception as meta_err:
                print(f"  [i] Предпросмотр метаданных пропущен ({meta_err}), продолжаем конвертацию...")

            try:
                card = upload_short_for_pnr(movie.pnr, src_path)
            except Exception as exc:
                print(f"  [X] Не удалось выгрузить шортс: {exc}")
                retry = input("  Попробовать другой файл? (y/n) [y]: ").strip().lower()
                if retry in ("n", "no", "н", "нет"):
                    break
                continue

            dest_file = get_media_dir() / "shorts" / Path(card["video_url"]).name
            size_mb = dest_file.stat().st_size / (1024 * 1024) if dest_file.is_file() else 0.0
            print("\n" + "=" * 74)
            print(f"  \033[1;32m[+] ШОРТС УСПЕШНО ВЫГРУЖЕН В БД!\033[0m")
            print(f"      Shorts ID:  \033[1m{card['shorts_id']}\033[0m")
            print(f"      Фильм:      {card['movie_title']} [{card['movie_pnr']}]")
            print(f"      Файл (MP4): {card['video_url']} ({size_mb:.2f} МБ, монолитный faststart)")
            print("=" * 74)

            more = input("\nВыгрузить ещё один шортс для этого фильма? (y/n) [n]: ").strip().lower()
            if more not in ("y", "yes", "д", "да"):
                print("\n[+] Выгрузка шортсов завершена.\n")
                break
    finally:
        db.close()


def list_shorts(pnr: Optional[str] = None) -> None:
    """Выводит таблицу всех зарегистрированных шортсов (или отфильтрованных по PNR)."""
    init_db()
    auth_cfg = get_auth_settings()
    init_shorts_db(auth_cfg)
    movies_db = Path(auth_cfg.MOVIES_DB_PATH)
    shorts_root = (get_media_dir() / "shorts").resolve()

    clean_pnr = pnr.strip().upper() if pnr else None
    with open_connection(movies_db, auth_cfg.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as conn:
        if clean_pnr:
            rows = conn.execute(
                """
                SELECT s.shorts_id, s.movie_id, m.pnr, m.title, s.shorts_path, s.created_at
                FROM Shorts s
                INNER JOIN movies m ON m.id = s.movie_id
                WHERE UPPER(m.pnr) = ?
                ORDER BY s.shorts_id ASC
                """,
                (clean_pnr,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT s.shorts_id, s.movie_id, m.pnr, m.title, s.shorts_path, s.created_at
                FROM Shorts s
                INNER JOIN movies m ON m.id = s.movie_id
                ORDER BY s.shorts_id ASC
                """
            ).fetchall()

    if not rows:
        suffix = f" для PNR '{clean_pnr}'" if clean_pnr else ""
        print(f"\n[!] Шортсы{suffix} пока не найдены в БД.\n")
        return

    print(f"\nВсего шортсов: {len(rows)}")
    print("-" * 126)
    print(f"{'ID':<5} | {'PNR':<8} | {'СТАТУС ФАЙЛА':<20} | {'ПУТЬ':<28} | {'ФИЛЬМ'}")
    print("-" * 126)
    for r in rows:
        rel = str(r["shorts_path"]).removeprefix("/media/shorts/")
        fpath = (shorts_root / rel).resolve()
        if not fpath.is_file():
            fstatus = "ОТСУТСТВУЕТ"
        else:
            is_frag, faststart = is_fragmented_mp4(fpath)
            if is_frag:
                fstatus = "fMP4 (нужен remux)"
            elif faststart:
                fstatus = "OK монолитный"
            else:
                fstatus = "moov в конце"
        print(f"{r['shorts_id']:<5} | {str(r['pnr'] or '-'):<8} | {fstatus:<20} | {str(r['shorts_path']):<28} | {r['title']}")
    print("-" * 126 + "\n")


def delete_short_by_id(shorts_id: int, *, delete_file: Optional[bool] = None) -> None:
    """Удаляет шортс по ID (с очисткой реакций/сохранений/баллов и опциональным удалением файла)."""
    init_db()
    auth_cfg = get_auth_settings()
    init_shorts_db(auth_cfg)
    movies_db = Path(auth_cfg.MOVIES_DB_PATH)

    with open_connection(movies_db, auth_cfg.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as conn:
        row = conn.execute(
            """
            SELECT s.shorts_id, s.shorts_path, m.pnr, m.title
            FROM Shorts s
            LEFT JOIN movies m ON m.id = s.movie_id
            WHERE s.shorts_id = ?
            LIMIT 1
            """,
            (int(shorts_id),),
        ).fetchone()
    if row is None:
        print(f"\n[X] Шортс с ID {shorts_id} не найден в БД.\n")
        return

    report = admin_delete_short(auth_cfg, int(shorts_id))
    print(
        f"\n[+] Шортс #{shorts_id} ({row['title'] or '?'} [{row['pnr'] or '?'}]) удалён из БД. "
        f"Очищено: реакций={report['removed_reactions']}, сохранений={report['removed_saved']}, "
        f"списано баллов фильма={report['points_subtracted']}."
    )

    should_del_file = delete_file
    if should_del_file is None:
        ans = input(f"Удалить файл {row['shorts_path']} с диска? (y/n) [n]: ").strip().lower()
        should_del_file = ans in ("y", "yes", "д", "да")

    if should_del_file:
        shorts_root = (get_media_dir() / "shorts").resolve()
        rel = str(row["shorts_path"]).removeprefix("/media/shorts/")
        target = (shorts_root / rel).resolve()
        if target.is_file() and target.is_relative_to(shorts_root):
            target.unlink()
            print(f"  [-] Файл удалён: media/shorts/{target.name}\n")
        else:
            print("  [i] Файл на диске уже отсутствовал.\n")
    else:
        print("  Файл на диске сохранён.\n")


def manage_shorts_menu() -> None:
    """Подменю просмотра и удаления шортсов."""
    print("\n--- УПРАВЛЕНИЕ КИНО-SHORTS ---")
    print("  1) Показать все шортсы")
    print("  2) Показать шортсы конкретного фильма по PNR")
    print("  3) Удалить шортс по ID")
    print("  0) Назад")
    sub = input("Ваш выбор: ").strip()
    if sub == "1":
        list_shorts()
    elif sub == "2":
        pnr = input("Введите 6-значный PNR: ").strip()
        if pnr:
            list_shorts(pnr=pnr)
    elif sub == "3":
        list_shorts()
        raw_id = input("Введите ID шортса для удаления: ").strip()
        if raw_id.isdigit() and int(raw_id) >= 1:
            delete_short_by_id(int(raw_id))


def main_interactive_menu():
    """Главное интерактивное меню."""
    print_banner()
    while True:
        print("Выберите действие:")
        print("  1) Добавить новый фильм или сериал (пошаговый мастер: тип -> PNR -> видео -> метаданные -> серии)")
        print("  2) Догрузить серии к существующему сериалу по PNR")
        print("  3) Показать список всех фильмов и сериалов в БД")
        print("  4) Показать список категорий")
        print("  5) Просмотреть карточку фильма/сериала по PNR")
        print("  6) Обновить медиафайлы (логотип / трейлер / постеры / баннеры) по PNR")
        print("  7) Удалить фильм/сериал по PNR (с опцией очистки файлов с диска)")
        print("  8) Настроить / изменить иконку категории")
        print("  9) Инициализировать / проверить таблицы БД и выполнить миграцию")
        print(" 10) Привязать IMDb ID или синхронизировать рейтинги (OMDb API)")
        print(" 11) Выгрузить шортс к фильму по PNR (автоконвертация в монолитный MP4)")
        print(" 12) Список / удаление шортсов")
        print("  0) Выход")

        try:
            choice = input("\nВаш выбор: ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\nВыход.")
            break

        if choice == "1":
            interactive_add_movie()
        elif choice == "2":
            add_episodes_to_existing_series()
        elif choice == "3":
            list_movies()
        elif choice == "4":
            list_categories()
        elif choice == "5":
            pnr = input("Введите 6-значный PNR: ").strip()
            if pnr:
                show_movie(pnr)
        elif choice == "6":
            update_movie_media_interactive()
        elif choice == "7":
            pnr = input("Введите PNR для удаления: ").strip()
            if pnr:
                delete_movie_by_pnr(pnr)
        elif choice == "8":
            manage_category_icon()
        elif choice == "9":
            init_db()
            init_shorts_db(get_auth_settings())
            print("\n[+] Таблицы базы данных и миграции успешно проверены.\n")
        elif choice == "10":
            manage_ratings_interactive()
        elif choice == "11":
            upload_shorts_interactive()
        elif choice == "12":
            manage_shorts_menu()
        elif choice in ("0", "q", "exit"):
            print("Работа завершена.")
            break
        else:
            print("  [!] Некорректный пункт меню. Повторите ввод.")


def main():
    parser = argparse.ArgumentParser(
        description="CLI-утилита для управления и наполнения базы данных кинохостинга Bochflix"
    )
    subparsers = parser.add_subparsers(dest="command")

    subparsers.add_parser("add", help="Интерактивно добавить фильм или сериал (с автопарсингом видео)")
    ep_parser = subparsers.add_parser("add-episode", help="Догрузить серии к существующему сериалу по PNR")
    ep_parser.add_argument("pnr", type=str, nargs="?", default=None, help="6-значный PNR сериала")

    short_parser = subparsers.add_parser(
        "add-short",
        help="Выгрузить шортс(ы) для фильма по PNR с конвертацией в монолитный MP4",
    )
    short_parser.add_argument("pnr", type=str, nargs="?", default=None, help="6-значный PNR фильма/сериала")
    short_parser.add_argument("videos", type=str, nargs="*", help="Путь(и) к исходным видеофайлам шортсов")

    list_shorts_parser = subparsers.add_parser("list-shorts", help="Показать список шортсов (все или по PNR)")
    list_shorts_parser.add_argument("--pnr", type=str, default=None, help="Отфильтровать по 6-значному PNR")

    del_short_parser = subparsers.add_parser("delete-short", help="Удалить шортс по ID")
    del_short_parser.add_argument("shorts_id", type=int, help="ID шортса (shorts_id)")
    del_short_parser.add_argument("--delete-file", action="store_true", help="Также удалить MP4 файл с диска")

    subparsers.add_parser("list", help="Показать все фильмы и сериалы в БД")
    subparsers.add_parser("categories", help="Показать все категории")
    subparsers.add_parser("icon", help="Настроить / изменить иконку категории")
    subparsers.add_parser("init", help="Инициализировать таблицы БД и выполнить миграцию")

    show_parser = subparsers.add_parser("show", help="Показать фильм/сериал по PNR")
    show_parser.add_argument("pnr", type=str, help="6-значный PNR")

    update_parser = subparsers.add_parser("update", help="Обновить медиаданные (логотип / трейлер / постеры)")
    update_parser.add_argument("pnr", type=str, nargs="?", default=None, help="6-значный PNR")

    delete_parser = subparsers.add_parser("delete", help="Удалить фильм/сериал по PNR")
    delete_parser.add_argument("pnr", type=str, help="6-значный PNR")

    sync_parser = subparsers.add_parser("sync-ratings", help="Синхронизировать рейтинги из OMDb API")
    sync_parser.add_argument("--force", action="store_true", help="Обновить даже свежие рейтинги")
    sync_parser.add_argument("--pnr", type=str, default=None, help="Обновить только запись с указанным PNR")

    imdb_parser = subparsers.add_parser("set-imdb", help="Привязать IMDb ID к фильму/сериалу и обновить рейтинг")
    imdb_parser.add_argument("pnr", type=str, help="6-значный PNR")
    imdb_parser.add_argument("imdb_id", type=str, help="IMDb ID (например tt0468569) или URL")

    args = parser.parse_args()

    if args.command == "add":
        interactive_add_movie()
    elif args.command == "add-episode":
        add_episodes_to_existing_series(args.pnr)
    elif args.command == "add-short":
        upload_shorts_interactive(args.pnr, args.videos or None)
    elif args.command == "list-shorts":
        list_shorts(args.pnr)
    elif args.command == "delete-short":
        delete_short_by_id(args.shorts_id, delete_file=True if args.delete_file else None)
    elif args.command == "list":
        list_movies()
    elif args.command == "categories":
        list_categories()
    elif args.command == "icon":
        manage_category_icon()
    elif args.command == "init":
        init_db()
        init_shorts_db(get_auth_settings())
        print("[+] База данных успешно инициализирована.")
    elif args.command == "show":
        show_movie(args.pnr)
    elif args.command == "update":
        update_movie_media_interactive(args.pnr)
    elif args.command == "delete":
        delete_movie_by_pnr(args.pnr)
    elif args.command == "sync-ratings":
        sync_ratings_cli(force=args.force, pnr=args.pnr)
    elif args.command == "set-imdb":
        set_imdb_id_cli(args.pnr, args.imdb_id)
    else:
        main_interactive_menu()


if __name__ == "__main__":
    main()
