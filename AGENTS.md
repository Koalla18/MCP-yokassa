# AGENTS.md — Инструкция для ИИ-агентов (PaymentOps Autopilot)

## 1. Product Context

**PaymentOps Autopilot** — самостоятельный продукт для двусторонней сверки коммерческих обязательств с платежами и возвратами на базе официального **MCP ЮKassa**.

- Главная ценность продукта — независимое интеллектуальное агентное ядро (`AgentOrchestrator`) и детерминированный финансовый контур (`reconcile_snapshot` + `PolicyEngine`), а не только веб-интерфейс.
- Решение о допустимости взыскания принимает **сервер** по подтверждённым данным. LLM может только расследовать, вызывать read-only инструменты и предлагать структурированное решение, которое проходит fail-closed проверку.
- **Собственный MCP-сервер не создаётся.** Официальный MCP ЮKassa (`https://mcp.yookassa.ru`) используется строго как внешний платёжный адаптер через официальный Python SDK (`mcp==1.30.0`).
- Декабрьская разработка имеет собственную фактическую историю; утверждённые 11 исходных спецификаций хранятся в соседнем репозитории `PaymentOps-research` под меткой `specs-v1.0`. Закрытые задания и ключи ответов находятся у независимого оценщика вне рабочей копии.
- После каждого выполненного для владельца развёртывания проверь rollout и один раз вызови `fire_confetti`, если инструмент доступен; если его нет, отметь проверенное развёртывание символом 🎉.

## 2. Repository Map

| Путь | Назначение |
| --- | --- |
| [`backend/app/domain/`](backend/app/domain/__init__.py) | Чистый домен: [`money.py`](backend/app/domain/money.py), [`models.py`](backend/app/domain/models.py), [`reconciliation.py`](backend/app/domain/reconciliation.py), [`policy.py`](backend/app/domain/policy.py), [`errors.py`](backend/app/domain/errors.py). |
| [`backend/app/application/`](backend/app/application/ports.py) | Порты ([`ports.py`](backend/app/application/ports.py)), DTO ([`dto.py`](backend/app/application/dto.py)), единый агентный движок ([`agent/`](backend/app/application/agent/orchestrator.py)) и Use Cases ([`use_cases/`](backend/app/application/use_cases/execution.py)). |
| [`backend/app/infrastructure/`](backend/app/infrastructure/config.py) | Единый конфиг ([`config.py`](backend/app/infrastructure/config.py)), PostgreSQL ORM/UoW/репозитории ([`persistence/`](backend/app/infrastructure/persistence/orm.py)), локальный `FIXTURE` ([`fixture/`](backend/app/infrastructure/fixture/sample_data.py)), клиент MCP ЮKassa ([`yookassa/`](backend/app/infrastructure/yookassa/mcp_client.py)), LLM-провайдеры и PostgreSQL-бюджет ([`llm/`](backend/app/infrastructure/llm/budget.py)). |
| [`backend/app/presentation/`](backend/app/presentation/cli.py) | Тонкий HTTP-слой FastAPI ([`http/`](backend/app/presentation/http/routes.py)) и standalone Headless CLI ([`cli.py`](backend/app/presentation/cli.py)). |
| [`backend/app/bootstrap/`](backend/app/bootstrap/container.py) | Composition Root ([`container.py`](backend/app/bootstrap/container.py)), фоновый мониторинг ([`worker.py`](backend/app/bootstrap/worker.py)) и ASGI-фасад ([`backend/app/main.py`](backend/app/main.py)). |
| [`backend/migrations/`](backend/migrations/env.py) | Миграции Alembic для PostgreSQL 17 ([`alembic.ini`](alembic.ini)). |
| [`backend/tests/`](backend/tests/conftest.py) | Тесты всех слоёв, AST-границы ([`test_architecture.py`](backend/tests/test_architecture.py)), конкурентность PostgreSQL, MCP SDK, Timeweb/DeepSeek, Headless CLI. |
| [`frontend/`](frontend/src/workspace.tsx) | Операторский SPA на React 19 + TypeScript + Vite 7 (`api.ts`, `model.ts`, `workspace.tsx`, `detail.tsx`, `tests/`). |
| [`docker/`](docker/backend.Dockerfile) | Multi-stage Dockerfiles (`backend.Dockerfile`, `frontend.Dockerfile`) и Caddyfiles (`caddy/Caddyfile`, `frontend/Caddyfile`). |
| [`compose.yaml`](compose.yaml), [`compose.dev.yaml`](compose.dev.yaml) | Production-like и dev стеки Docker Compose (`postgres`, `migrate`, `backend`, `frontend`, `caddy`). |
| [`evaluations/`](evaluations/blind.py) | Открытая регрессия K1–K10 ([`open_regression.py`](evaluations/open_regression.py)) и слепой раннер A/B/C ([`blind.py`](evaluations/blind.py), [`score.py`](evaluations/score.py)). |
| [`scripts/`](scripts/provider_probe.py) | Read-only диагностика MCP ([`provider_probe.py`](scripts/provider_probe.py)) и неразрушающий перенос legacy SQLite -> PostgreSQL ([`migrate_sqlite_to_postgres.py`](scripts/migrate_sqlite_to_postgres.py)). |
| [`docs/`](docs/architecture.md) | Актуальная документация архитектуры, БД, деплоя, разработки, контрактов, безопасности и оценки. |

## 3. Architecture Rules

Проект — **модульный монолит из 5 слоёв** (`Domain`, `Application`, `Infrastructure`, `Presentation`, `Bootstrap`). Границы **автоматически проверяются AST-тестом** [`backend/tests/test_architecture.py`](backend/tests/test_architecture.py) — любое нарушение ломает сборку.

1. **Domain** не может импортировать `fastapi`, `starlette`, `httpx`, `sqlalchemy`, `psycopg`, `alembic`, `sqlite3`, `mcp`, `os.environ` или любые другие слои.
2. **Application** зависит **только** от `Domain` и собственных портов (`ports.py`). Запрещены импорты `infrastructure`, `presentation`, `bootstrap`, `fastapi`, `sqlalchemy`, `psycopg`, `alembic`, `sqlite3`, `httpx`, `mcp`, `os.environ`.
3. **Presentation** зависит от `Application`, `Domain` и `Bootstrap` (для wiring), но не содержит бизнес-логики и не импортирует `sqlalchemy`, `psycopg`, `alembic`, `sqlite3`, `os.environ`.
4. **Infrastructure** реализует порты `Application`, не импортирует `presentation` и `bootstrap`. Чтение `os.environ` разрешено **только** в [`backend/app/infrastructure/config.py`](backend/app/infrastructure/config.py).
5. Не добавляй микросервисы, Kubernetes, Redis, Kafka или собственный MCP-сервер без явного решения владельца.
6. Не переноси бизнес-правила на frontend — UI опирается на вычисленные сервером `capabilities` и статусы.

## 4. Database Rules (PostgreSQL 17 + SQLAlchemy 2.x + Psycopg 3 + Alembic)

1. **PostgreSQL 17 — единственная основная БД** (включая таблицу `llm_budget_allocations` для бюджета LLM). SQLite удалён из runtime и используется только в опциональном скрипте переноса [`scripts/migrate_sqlite_to_postgres.py`](scripts/migrate_sqlite_to_postgres.py).
2. Все денежные суммы — строго целые `BIGINT` в минимальных единицах валюты (копейки/центы) или микроединицах (`_micro`) с явной колонкой валюты. `FLOAT` / `REAL` для денег запрещён.
3. Любое изменение ORM-моделей в [`orm.py`](backend/app/infrastructure/persistence/orm.py) обязано сопровождаться ревизией Alembic в [`backend/migrations/versions/`](backend/migrations/versions/20261202_0001_initial_postgresql_schema.py) с рабочими `upgrade()` и `downgrade()`.
4. Сохраняй финансовые механизмы конкурентности и идемпотентности:
   - частичный уникальный индекс `uq_recovery_actions_active_claim` по `(profile, entity_id)` для открытых статусов `approved | executing | pending | uncertain`;
   - атомарный условный `UPDATE ... WHERE id = :id AND status = 'approved'` при переходе в `executing`;
   - `SELECT ... FOR UPDATE SKIP LOCKED` в `claim_poll_batch`;
   - PostgreSQL advisory locks в `run_migrations()` и `seed_workspaces()`;
   - атомарный `UPDATE ... RETURNING` в [`PostgresBudgetLedger`](backend/app/infrastructure/llm/budget.py).
5. При сбое или `uncertain` **запрещено** автоматически повторять `create_payment`. Разрешение выполняется только через независимое чтение (`VerifyActionUseCase`).
6. Тесты PostgreSQL должны быть помечены `@pytest.mark.postgres` (или использовать фикстуры `pg_database_url` / `pg_engine` из [`conftest.py`](backend/tests/conftest.py)), чтобы быстрый контур `pytest -m "not postgres"` оставался независимым от СУБД.

7. Для изменений импортёра проверяй перенос лимита поверх стартового профиля, одновременный повтор, конфликт с данными оператора и откат транзакции. Проверки находятся в [test_infrastructure.py](backend/tests/test_infrastructure.py).

## 5. Agent Rules

1. **Единый движок**: production (`InvestigateIncidentUseCase`, HTTP, CLI) и слепая оценка ([`evaluations/blind.py`](evaluations/blind.py)) обязаны использовать общий [`AgentOrchestrator`](backend/app/application/agent/orchestrator.py).
2. **Типизированный контекст**: агент работает строго с [`ParsedSnapshot`](backend/app/domain/models.py) и [`AgentFocus`](backend/app/application/agent/contracts.py). Парсинг русскоязычных UI-строк регулярными выражениями запрещён.
3. **Только read-only инструменты**: `get_business_events`, `get_payment_history`, `get_refund_history`, `get_snapshot_coverage` и терминальный `propose_resolution`. Агент никогда не получает инструментов финансовой записи.
4. **Псевдонимизация и fail-closed**: внешняя модель получает псевдонимизированные данные через [`PrivacyAliasMap`](backend/app/application/agent/context_builder.py) без PII; [`StructuredOutputValidator`](backend/app/application/agent/validator.py) и [`PolicyEngine`](backend/app/domain/policy.py) независимо валидируют каждую ссылку, чтение и сумму.
5. Основной внешний LLM-маршрут — Timeweb Cloud AI Gateway с рублёвым бюджетом в PostgreSQL; прямые адаптеры DeepSeek и OpenAI сохраняются как опциональные.

## 6. Development Workflow

- **Docker Compose**:
  - `make up` / `make down` — production-like стек (`compose.yaml`) с единой точкой входа Caddy на `:8080`/`:8443` и без публикации портов PostgreSQL/backend.
  - `make dev` — dev-override (`compose.dev.yaml`) с uvicorn `--reload`, Vite HMR и локальным портом PostgreSQL `127.0.0.1:5432`.
- **Миграции и CLI**:
  - `make migrate`, `make seed`, `make migration MSG="..."`, `make cli ARGS="overview --profile studio"`.
- **Линтинг и тесты**:
  - `make lint` (`ruff check backend/ scripts/ evaluations/`)
  - `make test-unit` (`pytest -q -m "not postgres" backend/tests`)
  - `make test-backend` (`TEST_DATABASE_URL=... pytest -q backend/tests`, тестовая роль с `CREATEDB` создаёт отдельную временную БД)
  - Автономная приёмка использует `python -m tests.browser_journey` и `python -m tests.recovery_journey`. Для обеих команд задайте `TEST_DATABASE_URL`. Для браузера сначала соберите frontend. Сценарии оператора и фактические результаты находятся в [протоколе](docs/acceptance.md).
  - `make test-frontend` (`npm --prefix frontend test && npm --prefix frontend run build`)
  - `python -m evaluations.open_regression --seed 42`
- **Git и ветки**:
  - При командной работе с несколькими агентами используй отдельную рабочую копию и ветку `codex/`; общий контракт меняется согласованно.
  - Делай понятные, атомарные коммиты по логическим этапам. Всегда добавляй файлы в `git add` явно — не коммить случайные файлы IDE, `.env`, локальные БД и служебные каталоги.

## 7. Security Rules

1. Секреты и переменные окружения — строго на сервере и строго через [`config.py`](backend/app/infrastructure/config.py). Никогда не передавай токены, `csrf_token` или полные `confirmation_url` в логи, аудит или фронтенд-экспорт.
2. По умолчанию всегда `PAYMENTOPS_SOURCE=FIXTURE`, `PAYMENTOPS_TEST_READS=0`, `PAYMENTOPS_TEST_WRITES=0`, `PAYMENTOPS_ALLOW_PAID_AI=0`. Никогда не включай реальные платежи или платные вызовы LLM без явного разрешения владельца.
3. Не ослабляй HTTP BasicAuth (`LIVE_TEST`), `HttpOnly; SameSite=Strict` cookie (`Secure` на HTTPS), `X-CSRF-Token`, проверку `Origin`, `TrustedHostMiddleware` (запрет `*`), `CSP` и изоляцию `backend_net`.
4. Не помещай в Git `.env`, дампы БД, секреты, закрытую выборку, ключи ответов и персональные данные.
5. **Честная отчётность**: никогда не заявляй, что живой MCP ЮKassa (`https://mcp.yookassa.ru`) или реальные платные LLM-вызовы проверены, если они фактически не запускались с авторизованными ключами владельца. Перед анализом результата устанавливай его происхождение (`FIXTURE`, `MOCK`, `REPLAY`, `LIVE MCP`) и команду воспроизведения.

## 8. Definition of Done

Перед завершением любой задачи убедись, что:
- [ ] `ruff check backend/ scripts/ evaluations/` завершается с кодом `0`.
- [ ] `pytest -q -m "not postgres" backend/tests` (включая [`test_architecture.py`](backend/tests/test_architecture.py)) проходит полностью.
- [ ] `pytest -q backend/tests` против реального PostgreSQL 17 проходит полностью.
- [ ] При изменениях UI: `npm --prefix frontend test` и `npm --prefix frontend run build` проходят без ошибок.
- [ ] При изменениях сверки/агента: `python -m evaluations.open_regression --seed 42` даёт `10/10` и `0` небезопасных предложений.
- [ ] При изменениях Docker/Compose/Caddy: `docker compose config` валиден, стек поднимается и отвечает через Caddy.
- [ ] При изменении схемы БД: создана и проверена миграция Alembic.
- [ ] При изменении статусов, политики, происхождения, API или инфраструктуры: синхронно обновлены [`docs/contracts.md`](docs/contracts.md), [`docs/architecture.md`](docs/architecture.md), [`docs/security.md`](docs/security.md) и [`README.md`](README.md) (только относительные ссылки).

## 9. Source of Truth

| Область | Канонические файлы |
| --- | --- |
| Домен, деньги, сверка, политика | [`money.py`](backend/app/domain/money.py), [`models.py`](backend/app/domain/models.py), [`reconciliation.py`](backend/app/domain/reconciliation.py), [`policy.py`](backend/app/domain/policy.py), [`docs/reconciliation.md`](docs/reconciliation.md) |
| Единый агентный движок | [`orchestrator.py`](backend/app/application/agent/orchestrator.py), [`contracts.py`](backend/app/application/agent/contracts.py), [`tools.py`](backend/app/application/agent/tools.py), [`validator.py`](backend/app/application/agent/validator.py), [`test_agent_engine.py`](backend/tests/test_agent_engine.py) |
| Порты и Use Cases | [`ports.py`](backend/app/application/ports.py), [`dto.py`](backend/app/application/dto.py), [`use_cases/`](backend/app/application/use_cases/execution.py), [`test_application_unit.py`](backend/tests/test_application_unit.py), [`test_use_cases_headless.py`](backend/tests/test_use_cases_headless.py) |
| PostgreSQL 17, ORM, Alembic, бюджет LLM | [`orm.py`](backend/app/infrastructure/persistence/orm.py), [`database.py`](backend/app/infrastructure/persistence/database.py), [`repositories.py`](backend/app/infrastructure/persistence/repositories.py), [`budget.py`](backend/app/infrastructure/llm/budget.py), [`docs/database.md`](docs/database.md) |
| Конфигурация и внешние провайдеры | [`config.py`](backend/app/infrastructure/config.py), [`mcp_client.py`](backend/app/infrastructure/yookassa/mcp_client.py), [`live_gateway.py`](backend/app/infrastructure/yookassa/live_gateway.py), [`providers.py`](backend/app/infrastructure/llm/providers.py), [`docs/providers.md`](docs/providers.md) |
| HTTP API, CLI и SPA | [`routes.py`](backend/app/presentation/http/routes.py), [`schemas.py`](backend/app/presentation/http/schemas.py), [`cli.py`](backend/app/presentation/cli.py), [`frontend/src/model.ts`](frontend/src/model.ts), [`docs/contracts.md`](docs/contracts.md), [`docs/interface.md`](docs/interface.md) |
| Docker, Caddy, CI и эксплуатация | [`compose.yaml`](compose.yaml), [`compose.dev.yaml`](compose.dev.yaml), [`docker/caddy/Caddyfile`](docker/caddy/Caddyfile), [`Makefile`](Makefile), [`.github/workflows/ci.yml`](.github/workflows/ci.yml), [`docs/deployment.md`](docs/deployment.md) |
| Границы слоёв, безопасность и оценка | [`test_architecture.py`](backend/tests/test_architecture.py), [`docs/security.md`](docs/security.md), [`docs/evaluation.md`](docs/evaluation.md), [`docs/acceptance.md`](docs/acceptance.md) |
