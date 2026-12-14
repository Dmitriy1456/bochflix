# Воспроизводимая упаковка контейнера Bochflix (исключает e2e/, tests/, .env и data/)
FROM python:3.12-slim

ARG RELEASE_VERSION=dev
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RELEASE_VERSION=${RELEASE_VERSION}

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY auth ./auth
COPY backend ./backend
COPY user_data ./user_data
COPY recommendations ./recommendations
COPY db ./db
COPY front-end ./front-end
COPY scripts ./scripts
COPY run_server.py manage_db.py ./
RUN rm -rf auth/tests && echo "${RELEASE_VERSION}" > RELEASE_VERSION

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)" || exit 1

CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
