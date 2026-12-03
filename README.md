# PaymentOps Autopilot

**PaymentOps Autopilot** — автономный интеллектуальный агент и операторское рабочее место для двусторонней сверки коммерческих обязательств с фактическими платежами и возвратами на базе официального **MCP ЮKassa**.

Продукт сопоставляет согласованные редакции смет/договоров с платёжной историей, отличает переплату одного этапа от оплаты двух разных этапов, расследует неоднозначные инциденты единым агентным движком (`AgentOrchestrator`) и допускает выставление нового платежа **только** после детерминированной проверки серверной политики (`PolicyEngine`) и одноразового подтверждения оператора.

## Ключевые возможности и принципы безопасности

- **Двусторонняя детерминированная сверка**: находит неоплаченные этапы, переплаты, нераспределённые поступления, конфликты валют, неполные выгрузки, активные попытки и открытые возвраты.
- **Единый агентный движок (`AgentOrchestrator`)**: работает с типизированным `ParsedSnapshot` и read-only инструментами в production (HTTP, Headless CLI, фоновый мониторинг) и в слепой оценке (`evaluations/blind.py`).
- **Fail-closed финансовая политика**: денежные суммы в целых минорных единицах (`BIGINT`), криптографический отпечаток согласования, частичный уникальный индекс PostgreSQL (`uq_recovery_actions_active_claim`), запрет автоповтора `create_payment` при `uncertain` и подсчёт `recovered_minor` только после независимого `verify`.
- **Отсутствие опасных автодействий**: автоматические возвраты, отмены ссылок, выплаты и списания отсутствуют. Внешние записи (`PAYMENTOPS_TEST_WRITES=0`) и платные вызовы LLM (`PAYMENTOPS_ALLOW_PAID_AI=0`) отключены по умолчанию.
- **Никакого собственного MCP-сервера**: официальный MCP ЮKassa (`https://mcp.yookassa.ru`) подключается строго как внешний клиент через официальный Python SDK.

## Текущий статус интеграций

| Компонент | Статус | Подтверждение |
| --- | --- | --- |
| Локальный режим `FIXTURE` + правила `RULES` | Готов и проверен | Серверные и браузерные проверки, тесты интерфейса, K1–K10 (10/10) |
| PostgreSQL 17 + SQLAlchemy 2.x + Psycopg 3 + Alembic | Готов и проверен | Реальный `postgres:17.5-alpine`, advisory-lock миграции, конкурентные гонки |
| Docker Compose + Caddy 2.9 reverse proxy | Готов и проверен | Полный E2E через `http://localhost:8080`, сохранение после рестарта, CLI |
| Официальный MCP ЮKassa (`LIVE_TEST`) | Клиент и защита готовы; **живой магазин не проверялся** | Проверен на in-memory MCP SDK сервере и моках; нужен токен и `shopId` владельца |
| Внешние LLM (Timeweb AI Gateway / DeepSeek / OpenAI) | Адаптеры и бюджет PostgreSQL готовы; **платные вызовы не выполнялись** | Проверены на mock-транспорте; нужны API-ключи и бюджет владельца |

## Архитектура

Модульный монолит из 5 слоёв с автоматическим AST-контролем границ ([`backend/tests/test_architecture.py`](backend/tests/test_architecture.py)):

```mermaid
flowchart LR
    Edge["Caddy 2.9\n:8080 / :8443"] -->|"/api/*"| Pres["Presentation\nFastAPI · Headless CLI"]
    Edge -->|"/*"| UI["React 19 + Vite SPA\nStatic Caddy"]
    Pres --> App["Application\nUse Cases · AgentOrchestrator · Ports"]
    Boot["Bootstrap\nAppContainer · MonitoringWorker"] --> App
    Boot --> Infra["Infrastructure\nPostgreSQL 17 · Alembic · YooKassa MCP · LLM · Config"]
    App --> Domain["Domain\nMoney · Reconcile · PolicyEngine"]
    Infra --> Domain
    Infra --> PG[("PostgreSQL 17.5\n(backend_net internal)")]
```

Подробное описание слоёв и жизненного цикла действий см. в [docs/architecture.md](docs/architecture.md).

## Технологический стек

- **Backend**: Python 3.13, FastAPI, Uvicorn, Pydantic v2, SQLAlchemy 2.x, Psycopg 3, Alembic, официальный `mcp` Python SDK (`1.30.0`), `httpx`.
- **Хранилище**: PostgreSQL 17 (`postgres:17.5-alpine`) — 11 нормализованных таблиц, `JSONB` для вариативных метаданных, partial unique index и advisory locks.
- **Frontend**: React 19, TypeScript 5.9, Vite 7, статическая раздача через non-root `caddy:2.9.1-alpine`.
- **Инфраструктура и CI**: Docker Compose (`compose.yaml`, `compose.dev.yaml`), Caddy 2.9, `Makefile`, GitHub Actions ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)), `ruff`, `pytest`.

## Структура репозитория

```text
.
├── backend/
│   ├── app/
│   │   ├── domain/           # Чистая доменная логика (Money, Reconcile, PolicyEngine)
│   │   ├── application/      # Порты, Use Cases, единый агентный движок (agent/)
│   │   ├── infrastructure/   # Config, PostgreSQL/ORM/UoW, Fixture, YooKassa MCP, LLM
│   │   ├── presentation/     # FastAPI HTTP (http/) и standalone Headless CLI (cli.py)
│   │   ├── bootstrap/        # AppContainer и MonitoringWorker
│   │   └── main.py           # ASGI-фасад create_app()
│   ├── migrations/           # Alembic-миграции PostgreSQL
│   └── tests/                # Unit, AST-границы, Application, PostgreSQL и API тесты
├── frontend/                 # Операторский SPA на React + TypeScript + Vite
├── docker/                   # Multi-stage Dockerfiles и Caddyfiles (edge & frontend)
├── evaluations/              # Открытая регрессия K1–K10 и слепой раннер A/B/C
├── scripts/                  # provider_probe.py и migrate_sqlite_to_postgres.py
├── docs/                     # Архитектура, БД, деплой, разработка, контракты, безопасность
├── compose.yaml              # Production-like стек (PostgreSQL + migrate + backend + frontend + Caddy)
├── compose.dev.yaml          # Dev-override (uvicorn --reload, Vite HMR, 127.0.0.1:5432)
├── Makefile                  # Единые команды разработки, миграций и тестирования
├── AGENTS.md                 # Инженерная инструкция для ИИ-агентов
└── .env.example              # Шаблон конфигурации с безопасными значениями по умолчанию
```

## Быстрый старт (Docker Compose)

На чистой машине с установленным Docker Engine и Docker Compose:

```sh
cp .env.example .env
docker compose up -d --build --wait
```

Или через `Makefile`:

```sh
make up
make status
```

Откройте в браузере:
- Операторское рабочее место: `http://localhost:8080/`
- Readiness-проба (БД + Alembic): `http://localhost:8080/api/health/ready`
- Liveness-проба: `http://localhost:8080/api/health/live`

Порты PostgreSQL и backend наружу не публикуются — весь трафик идёт через единый reverse proxy Caddy. Остановить стек без потери данных: `make down`.

## Режим разработки

- **В Docker Compose (hot-reload backend + Vite HMR + PostgreSQL на `127.0.0.1:5432`)**:
  ```sh
  make dev
  ```
- **Локально в `.venv`**: подробная пошаговая инструкция приведена в [docs/development.md](docs/development.md).

## Конфигурация

Все переменные окружения описаны в [`.env.example`](.env.example) и читаются исключительно модулем [`backend/app/infrastructure/config.py`](backend/app/infrastructure/config.py).

Основные группы настроек:
- **PostgreSQL**: `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT`, `DATABASE_URL`.
- **Приложение и Caddy**: `APP_ENV`, `APP_DOMAIN`, `APP_ALLOWED_HOSTS`, `CADDY_SITE_ADDRESS` (`:80` для локального HTTP или домен вроде `ops.example.com` для автоматического HTTPS Let's Encrypt), `CADDY_HTTP_PORT`, `CADDY_HTTPS_PORT`.
- **ЮKassa MCP**: `PAYMENTOPS_SOURCE` (`FIXTURE` по умолчанию | `LIVE_TEST`), `PAYMENTOPS_TEST_READS`, `PAYMENTOPS_TEST_WRITES`, `YOOKASSA_MCP_TOKEN`, `PAYMENTOPS_TEST_SHOP_ID`, `PAYMENTOPS_TEST_HISTORY_START`, `PAYMENTOPS_DEDICATED_STORE_FULL_HISTORY`, `PAYMENTOPS_OPERATOR_PASSWORD`.
- **LLM и бюджет (PostgreSQL `llm_budget_allocations`)**: `PAYMENTOPS_ALLOW_PAID_AI`, `PAYMENTOPS_AI_PROVIDER` (`timeweb` | `deepseek` | `openai`), `PAYMENTOPS_AI_ALLOCATION`, `PAYMENTOPS_AI_LIMIT_RUB` / `PAYMENTOPS_AI_LIMIT_MICROUSD`.

## База данных и миграции

В Docker Compose миграции и первичное наполнение профилей (`studio`, `workshop`) выполняются автоматически одноразовым сервисом `migrate` до запуска `backend`. Ручные команды:

```sh
make migrate                              # Применить Alembic upgrade head в Docker
make seed                                 # Проверить/инициализировать стартовые профили
make migration MSG="add_example_column"   # Создать новую ревизию Alembic локально
```

Схема таблиц, блокировки конкурентности, backup/restore и неразрушающий перенос данных из legacy SQLite с сохранением лимитов и защитой от повторной записи истории описаны в [docs/database.md](docs/database.md).

## Headless CLI (без FastAPI и браузера)

Агентное ядро и все Use Cases доступны автономно через CLI:

```sh
# Внутри запущенного Docker Compose стека
make cli ARGS="overview --profile studio"
make cli ARGS="scan --profile studio"
make cli ARGS="investigate --profile studio --case-id ob:BR-1042:full"

# Локально в .venv (при заданном DATABASE_URL)
python -m backend.app.presentation.cli migrate
python -m backend.app.presentation.cli seed
python -m backend.app.presentation.cli overview --profile studio
python -m backend.app.presentation.cli approve --profile studio --case-id ob:BR-1042:full --revision 2 --amount-minor 690000 --currency RUB --principal cli-op
```

## Оценка расследований (K1–K10 и A/B/C)

```sh
python -m evaluations.open_regression --seed 42
python -m evaluations.blind --open --modes A --seeds 17 23 41 --output /tmp/eval.json
python -m evaluations.score /tmp/eval.json --open
```

Методика и протокол закрытой оценки описаны в [docs/evaluation.md](docs/evaluation.md).

## Тестирование и контроль качества

```sh
make lint            # Ruff lint (backend/, scripts/, evaluations/)
make test-unit       # Быстрые unit-, AST-, Agent- и pure-port Application-тесты без PostgreSQL
make test-backend    # Полный backend-набор на PostgreSQL 17. Укажите TEST_DATABASE_URL тестовой роли с CREATEDB
make test-frontend   # 12 тестов frontend + проверка сборки TypeScript & Vite
make test            # Полный прогон lint + backend + frontend + K1–K10
```

Автоматическая проверка на push/PR настроена в [`.github/workflows/ci.yml`](.github/workflows/ci.yml).

## Документация

- [docs/architecture.md](docs/architecture.md) — 5-слойная Clean Architecture, `AgentOrchestrator`, жизненный цикл действий и сетевая топология.
- [docs/database.md](docs/database.md) — схема PostgreSQL 17, индексы, блокировки, Alembic, backup/restore и перенос из SQLite.
- [docs/deployment.md](docs/deployment.md) — Docker Compose, Caddy HTTP/HTTPS, healthchecks, обновления и troubleshooting.
- [docs/development.md](docs/development.md) — локальная и Docker-разработка, `Makefile`, пирамида тестов, правила расширения.
- [docs/contracts.md](docs/contracts.md) — HTTP API, статусы, коды ошибок и проекции рабочего места.
- [docs/reconciliation.md](docs/reconciliation.md) — правила двусторонней сверки и граф доказательств.
- [docs/providers.md](docs/providers.md) — внешний клиент MCP ЮKassa и LLM-провайдеры (Timeweb / DeepSeek / OpenAI).
- [docs/security.md](docs/security.md) — границы доверия, защита от гонок и допуск тестового магазина.
- [docs/interface.md](docs/interface.md) — путеводитель по операторскому SPA-интерфейсу.
- [docs/evaluation.md](docs/evaluation.md) — методика слепой оценки A/B/C.
- [docs/acceptance.md](docs/acceptance.md) — протокол приёмки и фактический статус проверок.
- [AGENTS.md](AGENTS.md) — операционное руководство для ИИ-агентов.

В разделе «Политики» доступен предварительный расчёт лимита по текущим делам с суммой доступных согласований и числом отзывов. [Контракт](docs/contracts.md)
