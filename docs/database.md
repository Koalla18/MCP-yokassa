# База данных и миграции (PostgreSQL 17 + Alembic)

Основным хранилищем PaymentOps Autopilot является **PostgreSQL 17** (`postgres:17.5-alpine` в Docker Compose), подключённый через **SQLAlchemy 2.x** и синхронный драйвер **Psycopg 3** (`postgresql+psycopg://`). Миграции управляются через **Alembic** ([`alembic.ini`](../alembic.ini), [`backend/migrations/`](../backend/migrations/env.py)).

Весь код SQLAlchemy/Psycopg/Alembic строго изолирован в слое `Infrastructure` ([`backend/app/infrastructure/persistence/`](../backend/app/infrastructure/persistence/orm.py) и [`backend/app/infrastructure/llm/budget.py`](../backend/app/infrastructure/llm/budget.py)). Слои `Domain`, `Application` и `Presentation` не имеют зависимостей от БД — это проверяется AST-тестами в [`test_architecture.py`](../backend/tests/test_architecture.py).

## Схема таблиц (ревизия `0002_legacy_imports`)

Вместо хранения состояния в одном монолитном JSON-блобе данные нормализованы в **11 прикладных таблиц** (+ системная `alembic_version`) с точечным использованием `JSONB` там, где структура вариативна (дополнительные метаданные среза, структурированный вывод агента, телеметрия вызовов):

| Таблица | Назначение | Ключевые ограничения и индексы |
| --- | --- | --- |
| `workspaces` | Профили рабочих областей (`studio`, `workshop`, пользовательские), режим и лимит политики, флаги покрытия (`coverage_*`), `mode`, `merchant_id`, `as_of`, `source_metadata` (`JSONB`). | `PRIMARY KEY (profile)`, `CHECK (limit_minor >= 0)` |
| `obligations` | Текущие коммерческие обязательства профиля (заказ + этап, сумма в минорных единицах, валюта, `due_at`, `status`, `price_review`, `extra_json`). | `PRIMARY KEY (profile, id)`, `FK -> workspaces(profile) ON DELETE CASCADE`, индекс `(profile, entity_id, stage)` |
| `obligation_revisions` | Исторические редакции стоимости обязательства (`revision`, `amount_minor`, `effective_at`, `source`, `actor`, `evidence_id`). | `PRIMARY KEY (profile, obligation_id, revision)`, `FK -> obligations ON DELETE CASCADE`, `CHECK (amount_minor >= 0)` |
| `payment_snapshots` | Наблюдения платежей по профилю (`amount_minor`, `currency`, `status`, `entity_id`, `stage`, `created_at`, `extra_json`). | `PRIMARY KEY (profile, id)`, `FK -> workspaces ON DELETE CASCADE`, индекс `(profile, entity_id, stage)` |
| `refund_snapshots` | Наблюдения возвратов (`payment_id`, `amount_minor`, `currency`, `status`, `created_at`, `extra_json`). | `PRIMARY KEY (profile, id)`, `FK -> workspaces ON DELETE CASCADE`, индекс `(profile, payment_id)` |
| `recovery_actions` | Согласованные и исполненные финансовые действия оператора (статусы `approved`, `executing`, `pending`, `uncertain`, `succeeded`, `canceled`, `expired`, `fingerprint`, `principal`, `provider_id`, `confirmation_url`, `claimed_at`, `verified_at`, `expires_at`). | `PRIMARY KEY (id)`, `FK -> workspaces`, **partial unique index** `uq_recovery_actions_active_claim` по `(profile, entity_id)` при `status IN ('approved', 'executing', 'pending', 'uncertain')`, индекс по `(profile, status, claimed_at)` |
| `fixture_payments` | Синтетические платежи локального провайдера `FIXTURE` (используется исключительно `FixturePaymentGateway`). | `PRIMARY KEY (profile, id)`, `FK -> workspaces ON DELETE CASCADE` |
| `audit_events` | Неизменяемый журнал операторских и системных событий (`profile`, `at`, `kind`, `message`, `subject`). | `PRIMARY KEY (id)`, `FK -> workspaces ON DELETE CASCADE`, индекс `(profile, id DESC)` |
| `investigations` | Сохранённые результаты расследований `AgentOrchestrator` (`fingerprint`, `result_json` `JSONB`, телеметрия токенов и стоимости). | `PRIMARY KEY (id)`, `FK -> workspaces ON DELETE CASCADE`, индекс `(profile, case_id, fingerprint)` |
| `operator_sessions` | Хешированные cookie-сессии оператора (`token_digest`) и токены `csrf_token` с `expires_at`. | `PRIMARY KEY (token_digest)`, индекс `(expires_at)` |
| `llm_budget_allocations` | Транзакционный бюджетный регистр платных вызовов LLM (`allocation`, `currency`, `limit_micro`, `spent_micro`, `reserved_micro`). | `PRIMARY KEY (allocation)`, `CHECK (limit_micro >= 0 AND spent_micro >= 0 AND reserved_micro >= 0)` |

Записи `legacy_imports(kind, digest)` отмечают завершённый перенос рабочего реестра или бюджета. Составной первичный ключ сохраняется в той же транзакции, что и перенесённые данные.

### Связи таблиц

```mermaid
erDiagram
    workspaces ||--o{ obligations : owns
    obligations ||--o{ obligation_revisions : has
    workspaces ||--o{ payment_snapshots : tracks
    workspaces ||--o{ refund_snapshots : tracks
    workspaces ||--o{ recovery_actions : governs
    workspaces ||--o{ fixture_payments : simulates
    workspaces ||--o{ audit_events : logs
    workspaces ||--o{ investigations : stores
    operator_sessions {
        text token_digest PK
        text csrf_token
        double expires_at
    }
    llm_budget_allocations {
        text allocation PK
        text currency
        bigint limit_micro
        bigint spent_micro
        bigint reserved_micro
    }
```

## Денежные единицы и финансовые инварианты

1. **Никакого `FLOAT` для денег**: все денежные суммы хранятся в целых `BIGINT` (`amount_minor`, `limit_minor`, `limit_micro`, `spent_micro`, `reserved_micro`) с явной колонкой `currency`.
2. **Строго одно открытое действие на обязательство**: частичный уникальный индекс `uq_recovery_actions_active_claim` гарантирует на уровне СУБД, что в статусах `approved | executing | pending | uncertain` не может появиться второе действие для той же пары `(profile, entity_id)` — даже при параллельных запросах нескольких воркеров.
3. **Защита от гонок при исполнении (`ExecuteActionUseCase`)**:
   - `PostgresUnitOfWork.begin(write=True)` открывает явную транзакцию PostgreSQL.
   - Перед внешним вызовом `mark_executing` выполняет атомарный условный `UPDATE recovery_actions SET status = 'executing', claimed_at = :ts WHERE id = :id AND status = 'approved'`. При конкурентном вызове только один поток получает `rowcount == 1`; остальные получают `ConflictError` (HTTP 409) и не отправляют запрос провайдеру.
   - Фоновый мониторинг (`claim_poll_batch`) использует `SELECT ... FOR UPDATE SKIP LOCKED` для безопасного разбора ожидающих действий без дублирующего опроса.
4. **Восстановление после сбоя и `uncertain`**:
   - Если процесс упал после коммита `executing` или внешний вызов завершился таймаутом/некорректным ответом, действие переводится в `uncertain` (или остаётся заблокированным до `CLAIM_TIMEOUT_SECONDS`) и удерживает уникальный claim.
   - Повторный вызов `create_payment` заблокирован. Разрешение состояния возможно только через независимое чтение `VerifyActionUseCase`.
5. **Атомарный учёт бюджета LLM (`PostgresBudgetLedger`)**:
   - Инициализация бюджета использует `INSERT ... ON CONFLICT DO NOTHING`.
   - Резервирование выполняется одним атомарным `UPDATE llm_budget_allocations SET reserved_micro = reserved_micro + :reserve WHERE allocation = :alloc AND currency = :curr AND spent_micro + reserved_micro + :reserve <= limit_micro RETURNING ...`.
   - Завершение вызова переносит фактическую стоимость из `reserved_micro` в `spent_micro` с защитой от ухода в отрицательные значения (`GREATEST(0, ...)`). При сбое сети резерв удерживается до ручной сверки.

## Миграции Alembic и конкурентный запуск

Запуск миграций и сидирования защищён **PostgreSQL advisory locks** ([`database.py`](../backend/app/infrastructure/persistence/database.py)):
- `run_migrations()` берёт session-level lock `pg_advisory_lock(7422091842)` на время `alembic upgrade head`, затем освобождает его в `finally`. Параллельный запуск нескольких реплик или контейнеров идемпотентен и не приводит к гонке DDL.
- `seed_workspaces()` берёт транзакционный `pg_advisory_xact_lock(7422091843)` и проверяет изоляцию между `FIXTURE` и `LIVE MCP` (базу с данными другого `mode` или `shop_id` сервер отказывается переиспользовать).

При настройке через `POSTGRES_PASSWORD` передайте исходный пароль. SQLAlchemy кодирует его при сборке адреса. В готовом `DATABASE_URL` используйте URL-кодирование для специальных символов в пароле.

### Основные команды миграций

```sh
# Применить миграции и проинициализировать стартовые профили (в Docker Compose)
make migrate
make seed

# Или локально с активным DATABASE_URL
python -m backend.app.presentation.cli migrate
python -m backend.app.presentation.cli seed

# Создать новую ревизию после изменения ORM-моделей в backend/app/infrastructure/persistence/orm.py
make migration MSG="describe_schema_change"

# Проверить текущую ревизию Alembic
alembic current
```

В Docker Compose миграции выполняются выделенным одноразовым сервисом `migrate` (`PAYMENTOPS_AUTO_MIGRATE=0` у `backend`). При старте `backend` проверяет, что текущая ревизия БД совпадает с `head` (`verify_schema_current`), и отражает это в `/api/health/ready`.

## Резервное копирование и восстановление

```sh
# Снять логический дамп PostgreSQL из запущенного Docker Compose стека
docker compose exec -T postgres pg_dump -U "${POSTGRES_USER:-paymentops}" -d "${POSTGRES_DB:-paymentops}" --format=custom > backup-$(date +%Y%m%d-%H%M%S).dump

# Восстановить дамп в чистую БД (остановите backend перед восстановлением)
docker compose stop backend
docker compose exec -T postgres pg_restore -U "${POSTGRES_USER:-paymentops}" -d "${POSTGRES_DB:-paymentops}" --clean --if-exists < backup-YYYYMMDD-HHMMSS.dump
docker compose start backend
```

## Перенос данных из legacy SQLite (опционально)

Если у вас сохранилась старая локальная база SQLite от предыдущей итерации, используйте неразрушающий скрипт [`scripts/migrate_sqlite_to_postgres.py`](../scripts/migrate_sqlite_to_postgres.py):

```sh
python -m scripts.migrate_sqlite_to_postgres \
  --sqlite /path/to/old-desk.sqlite \
  --database-url "$DATABASE_URL" \
  --budget-sqlite /path/to/old-model-budget.sqlite
```

Запускайте команду из корня репозитория. Перед переключением приложения остановите запись в старую систему. Скрипт читает согласованный снимок SQLite и переносит обязательства, платежи, настройки политики, действия, аудит и расследования. Для переноса учёта расходов модели укажите файл бюджета. После переключения оператор входит заново.

Импортируйте в пустую PostgreSQL или в базу с исходными стартовыми профилями того же магазина и режима. Скрипт проверяет содержимое стартового профиля до замены и переносит режим, версию и лимит из SQLite. Конфликт с действующим профилем или бюджетом отменяет всю транзакцию. Если прежняя версия скрипта уже записала данные, повторите перенос в новую базу из исходной SQLite и сверьте результат перед переключением.

Повтор команды с тем же снимком возвращает нулевые счётчики уже перенесённых записей. Файл бюджета можно добавить вторым запуском. Параллельные запуски используют общую блокировку. Для проверки сравните лимиты обоих профилей и количество записей аудита и расследований с исходной базой.

Обзор и расследование собирают все части реестра в транзакции PostgreSQL `REPEATABLE READ, READ ONLY`. Решения, которым нужны профиль и действие, блокируют строки в порядке «профиль, затем действие». Чтение платёжного источника выполняется за пределами этих блокировок.

Для проверки восстановления задайте `TEST_DATABASE_URL` тестовой роли с `CREATEDB` и выполните `python -m tests.recovery_journey`. Сценарий проходит через публичный CLI в отдельных процессах, делает `pg_dump` ожидающего синтетического платежа и `pg_restore` во вторую временную базу. После повтора исполнения и независимой проверки он сверяет количество платежей и показатели двух профилей. В CI используются клиентские утилиты из того же контейнера PostgreSQL 17.5.
