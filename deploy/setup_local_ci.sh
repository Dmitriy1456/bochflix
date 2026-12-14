#!/usr/bin/env bash
# ==============================================================================
# Локальная настройка и запуск CI/CD-стенда Bochflix:
#   - Контуры Staging (:18080 -> :18000) и Production (:28080 -> :28000)
#   - Локальный Forgejo (http://127.0.0.1:3000) с включённым Forgejo Actions
#   - Локальный Forgejo Runner (host executor)
# Использование:
#   ./deploy/setup_local_ci.sh start   - Инициализировать и запустить Forgejo + Runner
#   ./deploy/setup_local_ci.sh stop    - Остановить Forgejo, Runner, Staging и Production
#   ./deploy/setup_local_ci.sh status  - Показать статус всех сервисов CI/CD и контуров
# ==============================================================================
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEPLOY_ROOT="${BOCHFLIX_DEPLOY_ROOT:-$HOME/.bochflix-deploy}"
FORGEJO_WORK="$DEPLOY_ROOT/forgejo"
RUNNER_DIR="$DEPLOY_ROOT/runner"
FORGEJO_BIN="$(command -v forgejo || echo /opt/homebrew/bin/forgejo)"
RUNNER_BIN="$(command -v forgejo-runner || echo /opt/homebrew/bin/forgejo-runner)"
PY_BIN="${PROJECT_DIR}/.venv/bin/python"
[ -x "$PY_BIN" ] || PY_BIN="$(command -v python3)"

stop_pid_file() {
    local f="$1"
    local name="$2"
    if [ -f "$f" ]; then
        local pid
        pid="$(cat "$f" 2>/dev/null || true)"
        if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
            kill "$pid" 2>/dev/null || true
            sleep 1
            kill -9 "$pid" 2>/dev/null || true
            echo "[*] Остановлен $name (PID $pid)"
        fi
        rm -f "$f"
    fi
}

cmd_start() {
    mkdir -p "$FORGEJO_WORK/custom/conf" "$FORGEJO_WORK/data" "$FORGEJO_WORK/log" "$RUNNER_DIR"

    # 1. Инициализация изолированных контуров Staging и Production
    "$PY_BIN" "$PROJECT_DIR/deploy/init_environments.py" --deploy-root "$DEPLOY_ROOT"

    # 2. Предпрогрев CI venv (чтобы прогоны пайплайна выполнялись за секунды)
    if [ ! -x "$DEPLOY_ROOT/ci-venv/bin/python" ]; then
        echo "[*] Создание CI venv: $DEPLOY_ROOT/ci-venv"
        /usr/local/bin/python3 -m venv "$DEPLOY_ROOT/ci-venv"
        "$DEPLOY_ROOT/ci-venv/bin/pip" install --quiet --disable-pip-version-check \
            -r "$PROJECT_DIR/requirements.txt" pytest ruff httpx
    fi

    # 3. Конфигурация локального Forgejo (SQLite3 + Actions)
    local app_ini="$FORGEJO_WORK/custom/conf/app.ini"
    if [ ! -f "$app_ini" ]; then
        local secret_key internal_token jwt_secret
        secret_key="$("$PY_BIN" -c 'import secrets; print(secrets.token_hex(32))')"
        internal_token="$("$PY_BIN" -c 'import secrets; print(secrets.token_hex(32))')"
        jwt_secret="$("$PY_BIN" -c 'import secrets; print(secrets.token_urlsafe(32))')"
        cat > "$app_ini" <<EOF
APP_NAME = Bochflix Local CI/CD (Forgejo)
RUN_MODE = prod

[database]
DB_TYPE  = sqlite3
PATH     = $FORGEJO_WORK/data/forgejo.db

[repository]
ROOT = $FORGEJO_WORK/data/repositories
DEFAULT_BRANCH = main

[server]
PROTOCOL         = http
DOMAIN           = 127.0.0.1
HTTP_ADDR        = 127.0.0.1
HTTP_PORT        = 3000
ROOT_URL         = http://127.0.0.1:3000/
DISABLE_SSH      = true
LFS_START_SERVER = false

[security]
INSTALL_LOCK   = true
SECRET_KEY     = $secret_key
INTERNAL_TOKEN = $internal_token

[oauth2]
JWT_SECRET = $jwt_secret

[service]
DISABLE_REGISTRATION = true
REQUIRE_SIGNIN_VIEW  = false

[actions]
ENABLED = true
DEFAULT_ACTIONS_URL = self

[log]
ROOT_PATH = $FORGEJO_WORK/log
MODE      = file
LEVEL     = Warn
EOF
        chmod 600 "$app_ini"
        echo "[+] Создана конфигурация Forgejo: $app_ini"
    fi

    # 4. Запуск Forgejo
    if ! curl -fsS http://127.0.0.1:3000/api/v1/version >/dev/null 2>&1; then
        nohup "$FORGEJO_BIN" web --work-path "$FORGEJO_WORK" --config "$app_ini" \
            >"$FORGEJO_WORK/log/stdout.log" 2>&1 &
        echo $! > "$FORGEJO_WORK/forgejo.pid"
        for _ in $(seq 1 30); do
            if curl -fsS http://127.0.0.1:3000/api/v1/version >/dev/null 2>&1; then
                break
            fi
            sleep 0.5
        done
        echo "[+] Forgejo запущен: http://127.0.0.1:3000"
    else
        echo "[=] Forgejo уже работает: http://127.0.0.1:3000"
    fi

    # 5. Создание локального администратора и API-токена (вне репозитория)
    local ci_creds="$DEPLOY_ROOT/forgejo_ci_creds.env"
    if [ ! -f "$ci_creds" ]; then
        local ci_pass ci_token
        ci_pass="$("$PY_BIN" -c 'import secrets; print("Ci" + secrets.token_hex(10) + "!")')"
        "$FORGEJO_BIN" admin user create \
            --work-path "$FORGEJO_WORK" --config "$app_ini" \
            --username bochflix-ci --password "$ci_pass" \
            --email ci@bochflix.local --admin --must-change-password=false >/dev/null 2>&1 || true
        ci_token="$("$FORGEJO_BIN" admin user generate-access-token \
            --work-path "$FORGEJO_WORK" --config "$app_ini" \
            --username bochflix-ci --token-name local-ci-token --scopes all --raw | tail -n 1)"
        cat > "$ci_creds" <<EOF
FORGEJO_USER=bochflix-ci
FORGEJO_PASS=$ci_pass
FORGEJO_TOKEN=$ci_token
EOF
        chmod 600 "$ci_creds"
        echo "[+] Создан локальный пользователь Forgejo bochflix-ci (секреты в $ci_creds)"
    fi
    # shellcheck disable=SC1090
    source "$ci_creds"

    # 6. Создание репозитория bochflix-ci/bochflix в локальном Forgejo
    curl -fsS -H "Authorization: token $FORGEJO_TOKEN" -H "Content-Type: application/json" \
        -X POST http://127.0.0.1:3000/api/v1/user/repos \
        -d '{"name":"bochflix","private":false,"auto_init":false,"default_branch":"main"}' >/dev/null 2>&1 || true

    # 7. Регистрация и запуск Forgejo Runner (host executor, без Docker)
    local runner_cfg="$RUNNER_DIR/config.yaml"
    if [ ! -f "$runner_cfg" ]; then
        "$RUNNER_BIN" generate-config > "$runner_cfg"
        # Используем встроенный host-исполнитель и локальную рабочую папку
        "$PY_BIN" -c "
from pathlib import Path
p = Path('$runner_cfg')
txt = p.read_text(encoding='utf-8')
txt = txt.replace('labels: []', 'labels:\n    - \"host:host\"')
txt = txt.replace('  workdir_parent:', '  workdir_parent: \"$RUNNER_DIR/work\" #')
p.write_text(txt, encoding='utf-8')
"
    fi

    if [ ! -f "$RUNNER_DIR/.runner" ]; then
        local reg_token
        reg_token="$("$FORGEJO_BIN" forgejo-cli actions generate-runner-token \
            --work-path "$FORGEJO_WORK" --config "$app_ini" | tail -n 1)"
        (cd "$RUNNER_DIR" && "$RUNNER_BIN" register --no-interactive \
            --instance http://127.0.0.1:3000 \
            --token "$reg_token" \
            --name bochflix-mac-runner \
            --labels "host:host")
        echo "[+] Зарегистрирован локальный Forgejo Runner (bochflix-mac-runner, label=host)"
    fi

    if [ ! -f "$RUNNER_DIR/runner.pid" ] || ! kill -0 "$(cat "$RUNNER_DIR/runner.pid")" 2>/dev/null; then
        (cd "$RUNNER_DIR" && nohup "$RUNNER_BIN" daemon --config "$runner_cfg" \
            >"$RUNNER_DIR/runner.log" 2>&1 & echo $! > "$RUNNER_DIR/runner.pid")
        sleep 1
        echo "[+] Запущен локальный Forgejo Runner (daemon)"
    else
        echo "[=] Forgejo Runner уже работает"
    fi
}

cmd_stop() {
    stop_pid_file "$RUNNER_DIR/runner.pid" "Forgejo Runner"
    stop_pid_file "$FORGEJO_WORK/forgejo.pid" "Forgejo"
    for env_name in staging production; do
        stop_pid_file "$DEPLOY_ROOT/$env_name/run/nginx.pid" "Nginx ($env_name)"
        stop_pid_file "$DEPLOY_ROOT/$env_name/run/uvicorn.pid" "Uvicorn ($env_name)"
    done
}

cmd_status() {
    echo "=== CI/CD и контуры Bochflix ==="
    curl -fsS http://127.0.0.1:3000/api/v1/version >/dev/null 2>&1 \
        && echo "🟢 Forgejo UI:    http://127.0.0.1:3000" \
        || echo "🔴 Forgejo UI:    ОСТАНОВЛЕН"
    if [ -f "$RUNNER_DIR/runner.pid" ] && kill -0 "$(cat "$RUNNER_DIR/runner.pid")" 2>/dev/null; then
        echo "🟢 Forgejo Runner: РАБОТАЕТ (PID $(cat "$RUNNER_DIR/runner.pid"))"
    else
        echo "🔴 Forgejo Runner: ОСТАНОВЛЕН"
    fi
    "$PY_BIN" "$PROJECT_DIR/deploy/monitor.py" --deploy-root "$DEPLOY_ROOT" || true
}

case "${1:-status}" in
    start)  cmd_start ;;
    stop)   cmd_stop ;;
    status) cmd_status ;;
    *)
        echo "Использование: $0 {start|stop|status}"
        exit 1
        ;;
esac
