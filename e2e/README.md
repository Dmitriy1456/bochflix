# End-to-End и нагрузочные тесты Bochflix (`e2e/`)

Отдельный набор сквозных (E2E) и нагрузочных тестов, размещённый вне кода приложения и не входящий в поставляемую сборку. Тесты запускаются против **уже поднятого окружения** (локального стенда Nginx + FastAPI или контура Staging), адрес которого передаётся снаружи.

## Предварительный запуск локального стенда

```bash
./server.sh start -d
./server.sh status
```

## Запуск E2E-тестов

```bash
# Через переменную окружения (локальный стенд Nginx :8080)
BOCHFLIX_BASE_URL=http://localhost:8080 .venv/bin/pytest e2e/ -v

# Или через CLI-флаг (например, против Staging или напрямую против FastAPI :8000)
.venv/bin/pytest e2e/ -v --base-url=http://127.0.0.1:8000
```

## Запуск базового нагрузочного тестирования

```bash
BOCHFLIX_BASE_URL=http://localhost:8080 .venv/bin/python e2e/load_test.py
```

## Остановка локального стенда

```bash
./server.sh stop
```
