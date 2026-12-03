# Руководство разработчика

Этот документ описывает локальную среду разработки, рабочий цикл через Docker Compose и без Docker, пирамиду тестов, линтинг и правила расширения архитектуры.

## Предварительные требования

- **Docker Engine** 24+ и **Docker Compose** v2+ (для контейнеризированного запуска и интеграционных тестов PostgreSQL).
- **Python 3.13** (рекомендуется виртуальное окружение `.venv`).
- **Node.js 22.14+** и **npm** (для разработки и сборки `frontend/`).

## Два режима разработки

### 1. Разработка через Docker Compose (`compose.dev.yaml`)

Запускает PostgreSQL 17.5 (с публикацией **только** на `127.0.0.1:5432`), Alembic `migrate`, `backend` с `--reload` и примонтированным `./backend`, Vite HMR dev-сервер и Caddy на `http://localhost:8080`:

```sh
cp .env.example .env
make dev
```

### 2. Локальная разработка в `.venv`

Поднимите только PostgreSQL (например, `docker compose -f compose.yaml -f compose.dev.yaml up -d postgres`), установите зависимости и примените миграции:

```sh
python3.13 -m venv .venv
source .venv/bin/activate
pip install -c constraints.txt -r requirements.txt -r requirements-provider.txt -r requirements-dev.txt

export DATABASE_URL="postgresql+psycopg://paymentops:paymentops@127.0.0.1:5432/paymentops"
python -m backend.app.presentation.cli migrate
python -m backend.app.presentation.cli seed

# Запуск API (в первом терминале)
uvicorn backend.app.main:app --host 127.0.0.1 --port 8787 --reload

# Запуск frontend Vite dev server (во втором терминале)
npm --prefix frontend ci
npm --prefix frontend run dev
```

## Основные команды `Makefile`

| Команда | Назначение |
| --- | --- |
| `make up` / `make down` | Поднять / остановить production-like Docker Compose стек (данные сохраняются). |
| `make dev` | Запустить dev-стек с reload backend, Vite HMR и локальным портом PostgreSQL `127.0.0.1:5432`. |
| `make migrate` / `make seed` | Применить Alembic-миграции / проинициализировать стартовые профили. |
| `make migration MSG="..."` | Сгенерировать новую ревизию Alembic после изменения [`orm.py`](../backend/app/infrastructure/persistence/orm.py). |
| `make cli ARGS="..."` | Выполнить команду Headless CLI внутри контейнера `backend`. |
| `make lint` / `make format` | Проверить / отформатировать Python-код через `ruff`. |
| `make test-unit` | Быстрые unit-, AST-, Agent- и pure-port Application-тесты **без PostgreSQL**. |
| `make test-backend` | Полный набор backend-тестов (включая PostgreSQL 17, Alembic и конкурентность). |
| `make test-frontend` | Тесты `frontend/` и проверка production-сборки (`tsc --noEmit && vite build`). |
| `make test` | Полный локальный прогон: `lint` + `test-backend` + `test-frontend` + открытая регрессия K1–K10. |

## Пирамида тестирования

Конфигурация `pytest` задана в [`pyproject.toml`](../pyproject.toml) с маркерами `unit`, `application`, `infrastructure`, `integration`, `postgres`.

1. **Быстрый контур без БД (`pytest -m "not postgres" backend/tests`)**:
   - [`test_architecture.py`](../backend/tests/test_architecture.py) — AST-контроль границ 5 слоёв и запрет SQLAlchemy/Psycopg/Alembic/FastAPI/`os.environ` вне разрешённых модулей;
   - [`test_domain.py`](../backend/tests/test_domain.py), [`test_domain_policy.py`](../backend/tests/test_domain_policy.py) — чистая денежная арифметика, двусторонняя сверка, `PolicyEngine`;
   - [`test_application_unit.py`](../backend/tests/test_application_unit.py) — Use Cases на чистых in-memory fake-портах;
   - [`test_agent_engine.py`](../backend/tests/test_agent_engine.py), [`test_evaluation_blind.py`](../backend/tests/test_evaluation_blind.py) — единый `AgentOrchestrator`, read-only инструменты, валидатор и бенчмарк-харнесс;
   - [`test_providers_mcp.py`](../backend/tests/test_providers_mcp.py) — контракт официального MCP Python SDK (in-memory сервер и моки).
2. **Интеграционный контур с реальным PostgreSQL 17 (`TEST_DATABASE_URL=... pytest backend/tests`)**:
   - Фикстуры в [`backend/tests/conftest.py`](../backend/tests/conftest.py) используют `TEST_DATABASE_URL` для создания отдельной базы со случайным именем. Тестовой роли требуется `CREATEDB`. Миграции и очистка таблиц выполняются в этой временной базе. После прогона pytest удаляет её.
   - Проверяются конкурентные гонки (`8` параллельных исполнителей -> `1` платёж), `uncertain`-восстановление после рестарта, `PostgresBudgetLedger`, конкурентные advisory-lock миграции, скрипт миграции SQLite -> PostgreSQL, Headless CLI и HTTP API.
3. **Открытая регрессия K1–K10**:
   - `python -m evaluations.open_regression --seed 42`
   - `python -m evaluations.blind --open --modes A --seeds 17 23 41 --output /tmp/eval.json && python -m evaluations.score /tmp/eval.json --open`
4. **Frontend и браузерный E2E**:
   - `npm --prefix frontend test && npm --prefix frontend run build`
   - Браузерный прогон в CI использует PostgreSQL 17 и Chromium. Локально соберите SPA командой `npm --prefix frontend run build` и запустите `python -m tests.browser_journey --channel chrome` с `TEST_DATABASE_URL` тестовой роли. Каждый прогон создаёт и удаляет собственную базу. Опция `--url` предназначена для отдельно подготовленного синтетического стенда с режимом RULES и меняет его тестовые записи.

## Как безопасно расширять систему

### Добавление нового Use Case

1. Определите входной/выходной DTO в [`backend/app/application/dto.py`](../backend/app/application/dto.py).
2. Если нужен новый метод хранилища или внешнего сервиса — добавьте его в протоколы [`backend/app/application/ports.py`](../backend/app/application/ports.py).
3. Реализуйте Use Case в [`backend/app/application/use_cases/`](../backend/app/application/use_cases/) без импортов `fastapi`, `sqlalchemy`, `psycopg` и `infrastructure`.
4. Подключите Use Case в [`AppContainer`](../backend/app/bootstrap/container.py) и при необходимости выведите в [`routes.py`](../backend/app/presentation/http/routes.py) и [`cli.py`](../backend/app/presentation/cli.py).
5. Напишите pure-port unit-тест (без PostgreSQL) и интеграционный тест.

### Изменение схемы PostgreSQL

1. Обновите модели в [`backend/app/infrastructure/persistence/orm.py`](../backend/app/infrastructure/persistence/orm.py) и соответствующие методы репозиториев в [`repositories.py`](../backend/app/infrastructure/persistence/repositories.py).
2. Создайте ревизию Alembic: `make migration MSG="add_feature_column"`, проверьте сгенерированные `upgrade()` и `downgrade()` вручную.
3. Прогоните `cli migrate`, `pytest backend/tests` и проверьте `alembic current`.

### Изменение публичных контрактов

При изменении статусов действий, политики, кодов происхождения или формата денежных полей обновляйте синхронно:
- схемы HTTP [`schemas.py`](../backend/app/presentation/http/schemas.py) и клиентские типы [`frontend/src/model.ts`](../frontend/src/model.ts);
- документацию [`contracts.md`](contracts.md), [`architecture.md`](architecture.md), [`security.md`](security.md);
- соответствующие тесты backend и frontend.
