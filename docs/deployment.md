# Развёртывание и Docker Compose

PaymentOps Autopilot поставляется в виде готового контейнеризированного стека на базе **Docker Compose** и единого reverse proxy **Caddy 2.9**.

## Состав сервисов (`compose.yaml`)

| Сервис | Базовый образ (pinned) | Сети | Порты на хосте | Назначение и healthcheck |
| --- | --- | --- | --- | --- |
| `postgres` | `postgres:17.5-alpine` | `backend_net` (internal) | **Не публикуется** | PostgreSQL 17 с постоянным volume `postgres_data`. Healthcheck: `pg_isready`. |
| `migrate` | `docker/backend.Dockerfile` (`python:3.13.3-slim`) | `backend_net` (internal) | **Не публикуется** | Одноразовый init-контейнер (`restart: "no"`): выполняет `cli migrate && cli seed` после готовности `postgres`. |
| `backend` | `docker/backend.Dockerfile` (`python:3.13.3-slim`) | `backend_net`, `edge_net` | **Не публикуется** | FastAPI + Uvicorn (non-root `paymentops`, `STOPSIGNAL SIGTERM`, `--proxy-headers`, без `--reload`). Стартует только после `migrate: service_completed_successfully`. Healthcheck: `/api/health/ready`. |
| `frontend` | `docker/frontend.Dockerfile` (`node:22.14-alpine` -> `caddy:2.9.1-alpine`) | `edge_net` | **Не публикуется** | Статическая production-сборка React/Vite SPA, раздаваемая non-root Caddy на внутреннем порту `8080`. Healthcheck: `/healthz`. |
| `caddy` | `caddy:2.9.1-alpine` | `edge_net` | `${CADDY_HTTP_PORT:-8080}:80`, `${CADDY_HTTPS_PORT:-8443}:443` | Единая внешняя точка входа: проксирует `/api/*` в `backend:8787` (без обрезки префикса `/api`) и все остальные пути в `frontend:8080`. |

### Сетевая изоляция и volumes

- **`backend_net` (`internal: true`)** — изолированная внутренняя сеть без выхода в интернет. `postgres` и `migrate` подключены только к ней; `caddy` и `frontend` не имеют сетевого доступа к PostgreSQL.
- **`edge_net`** — сеть маршрутизации между `caddy`, `frontend` и `backend` (плюс исходящий HTTPS из `backend` к внешнему MCP ЮKassa / LLM Gateway только если они явно разрешены).
- **Volumes**:
  - `postgres_data` — данные PostgreSQL 17 (`/var/lib/postgresql/data`);
  - `caddy_data` — TLS-сертификаты и ACME-состояние Caddy (`/data`);
  - `caddy_config` — runtime-конфигурация Caddy (`/config`).

## Быстрый запуск (локальный HTTP-режим по умолчанию)

```sh
cp .env.example .env
docker compose up -d --build --wait
docker compose ps
```

После запуска:
- Операторский интерфейс: `http://localhost:8080/`
- Liveness-проба: `http://localhost:8080/api/health/live`
- Readiness-проба (проверяет PostgreSQL и ревизию Alembic): `http://localhost:8080/api/health/ready`
- Конфигурация режима: `http://localhost:8080/api/config`

По умолчанию стек запускается в безопасном оффлайн-режиме `PAYMENTOPS_SOURCE=FIXTURE`, `PAYMENTOPS_TEST_READS=0`, `PAYMENTOPS_TEST_WRITES=0`, `PAYMENTOPS_ALLOW_PAID_AI=0`.

## Публичный домен и автоматический HTTPS (Caddy TLS)

Для развёртывания на публичном домене с автоматическими сертификатами Let's Encrypt настройте в `.env`:

```dotenv
APP_ENV=production
APP_DOMAIN=ops.example.com
APP_ALLOWED_HOSTS=ops.example.com,backend,localhost,127.0.0.1
CADDY_SITE_ADDRESS=ops.example.com
CADDY_HTTP_PORT=80
CADDY_HTTPS_PORT=443
```

При необходимости уведомлений о продлении сертификатов раскомментируйте `email` в [`docker/caddy/Caddyfile`](../docker/caddy/Caddyfile).

Как взаимодействуют Caddy и меры безопасности backend:
1. Caddy автоматически передаёт оригинальный `Host`, `X-Forwarded-Proto` (`https`) и `X-Forwarded-For`.
2. Uvicorn запущен с `--proxy-headers --forwarded-allow-ips=*`, поэтому Starlette корректно определяет `request.url.scheme == "https"`.
3. `auth.py` автоматически выставляет флаг `Secure` на `HttpOnly SameSite=Strict` cookie сессии при HTTPS и валидирует заголовок `Origin` относительно `request.base_url`.
4. `TrustedHostMiddleware` разрешает только хосты из `APP_ALLOWED_HOSTS` / `APP_DOMAIN` (wildcard `*` отклоняется).
5. HTTP BasicAuth (при `PAYMENTOPS_SOURCE=LIVE_TEST`) пропускает **только** внутренние пробы `/api/health/live` и `/api/health/ready`; все остальные `/api/*` и рабочие маршруты защищены.

## Обновление приложения

```sh
git pull
docker compose build
docker compose run --rm migrate
docker compose up -d --wait
```

Благодаря advisory-lock в Alembic (`run_migrations`) повторный запуск `migrate` полностью идемпотентен.

## Проверка и эксплуатация

```sh
# Статус и healthcheck всех сервисов
make status

# Логи в реальном времени
make logs

# Запуск Headless CLI внутри backend-контейнера
make cli ARGS="overview --profile studio"
make cli ARGS="scan --profile studio"

# Остановка с сохранением данных PostgreSQL
make down

# Полный сброс локальных volumes (ОПАСНО: удаляет БД и сертификаты)
make reset-volumes CONFIRM=YES
```

## Устранение неполадок

| Симптом | Причина и решение |
| --- | --- |
| `backend` не переходит в `healthy` | Проверьте `docker compose logs migrate backend`. Убедитесь, что `migrate` завершился с кодом `0`, а `POSTGRES_PASSWORD` не менялся после первичной инициализации volume `postgres_data`. |
| HTTP `400 Invalid host header` | Домен запроса отсутствует в `APP_ALLOWED_HOSTS` / `APP_DOMAIN`. Добавьте домен в `.env` и пересоздайте `backend`. |
| HTTP `403 Источник запроса не совпадает с приложением` | Заголовок `Origin` не совпадает со схемой/хостом/портом, по которому вы открыли Caddy (проверьте `CADDY_SITE_ADDRESS` и `CADDY_HTTP_PORT`). |
| `postgres` не доступен с хоста | В `compose.yaml` порт `5432` намеренно не публикуется. Для локальной отладки используйте `compose.dev.yaml` (`make dev`), который открывает `127.0.0.1:5432` только на loopback. |
| Конфликт порта `8080` или `8443` | Задайте свободные `CADDY_HTTP_PORT` / `CADDY_HTTPS_PORT` в `.env`. |
