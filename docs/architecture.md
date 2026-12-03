# Архитектура PaymentOps Autopilot

PaymentOps Autopilot построен как **модульный монолит** на принципах **Clean Architecture**, **DDD Lite** и **Ports & Adapters**. Главная цель архитектуры — изолировать финансовые инварианты и интеллектуальный агентный движок от HTTP-фреймворка, базы данных, UI и конкретных внешних транспортов.

Соблюдение границ слоёв проверяется автоматически на уровне AST-анализа импортов в [test_architecture.py](../backend/tests/test_architecture.py).

## Пять слоёв архитектуры

```mermaid
flowchart TD
    P["Presentation Layer\nFastAPI HTTP · Headless CLI · React SPA"]
    B["Bootstrap Layer\nAppContainer · MonitoringWorker · ASGI Facade"]
    A["Application Layer\nUse Cases · AgentOrchestrator · Ports & DTO"]
    I["Infrastructure Layer\nPostgreSQL/SQLAlchemy/Alembic · YooKassa MCP · LLM · Fixture · Config"]
    D["Domain Layer\nMoney · ParsedSnapshot · Reconcile · PolicyEngine · Errors"]

    P --> A
    P --> D
    B --> A
    B --> I
    B --> P
    A --> D
    I --> A
    I --> D
```

| Слой | Каталог / точка входа | Ответственность | Жёсткие запреты (AST-тест) |
| --- | --- | --- | --- |
| **Domain** | [`backend/app/domain/`](../backend/app/domain/__init__.py) | Чистая предметная логика: `Money`, типизированный `ParsedSnapshot`, двусторонняя сверка `reconcile_snapshot`, `PolicyEngine`, доменные ошибки и граф доказательств. | Нет `fastapi`, `starlette`, `httpx`, `sqlalchemy`, `psycopg`, `alembic`, `sqlite3`, `mcp`, `os.environ`, импортов других слоёв. |
| **Application** | [`backend/app/application/`](../backend/app/application/ports.py) | Независимые порты (`UnitOfWorkFactory`, `PaymentGateway`, `LLMProvider`, `Clock`), единый агентный движок (`AgentOrchestrator`) и прикладные Use Cases (`scan`, `investigate`, `approvals`, `execution`, `workspace`). | Нет `fastapi`, `starlette`, `sqlalchemy`, `psycopg`, `alembic`, `sqlite3`, `httpx`, `mcp`, `infrastructure`, `presentation`, `bootstrap`, `os.environ`. |
| **Infrastructure** | [`backend/app/infrastructure/`](../backend/app/infrastructure/config.py) | Единая точка чтения `os.environ` (`config.py`), PostgreSQL 17 ORM/UoW/репозитории (`persistence/`), Alembic-миграции (`backend/migrations/`), клиент официального MCP ЮKassa (`yookassa/`), `FixturePaymentGateway` (`fixture/`), адаптеры LLM и рублёвый/долларовый бюджет (`llm/`). | Не импортирует `presentation` и `bootstrap`; `os.environ` читается только в `config.py`. |
| **Presentation** | [`backend/app/presentation/`](../backend/app/presentation/cli.py), [`frontend/`](../frontend/src/workspace.tsx) | Тонкий HTTP-адаптер FastAPI (`http/`), standalone Headless CLI (`cli.py`) без FastAPI/UI и операторский SPA-интерфейс React/Vite (`frontend/`). | Нет бизнес-правил в роутах; нет `sqlalchemy`, `psycopg`, `alembic`, `sqlite3`, `os.environ`. |
| **Bootstrap** | [`backend/app/bootstrap/`](../backend/app/bootstrap/container.py), [`backend/app/main.py`](../backend/app/main.py) | Composition Root (`AppContainer`), фоновый `MonitoringWorker`, запуск/остановка пула соединений и ASGI-фасад `create_app()`. | Не дублирует доменную логику. |

## Единый агентный движок (`AgentOrchestrator`)

Production (`InvestigateIncidentUseCase`, HTTP, Headless CLI) и независимая оценка ([`evaluations/blind.py`](../evaluations/blind.py)) используют **один и тот же** оркестратор [`AgentOrchestrator`](../backend/app/application/agent/orchestrator.py):

```mermaid
sequenceDiagram
    participant Caller as UseCase / CLI / Benchmark
    participant Orch as AgentOrchestrator
    participant Ctx as ContextBuilder & PrivacyAliasMap
    participant Tools as ToolRegistry (Read-Only)
    participant LLM as LLMProvider (or RULES)
    participant Val as StructuredOutputValidator & PolicyEngine

    Caller->>Orch: investigate(ParsedSnapshot, AgentFocus, AgentBudget)
    Orch->>Ctx: build_minimal_focus_context (aliases, no PII)
    loop Up to step/time budget
        Orch->>LLM: chat(system, history, read_only_tools)
        alt Read tool call
            Orch->>Tools: execute read tool (business / payments / refunds / coverage)
            Tools-->>Orch: aliased typed observation
        else Finish tool call (propose_resolution)
            Orch->>Val: validate references, reads, amounts, policy
            Val-->>Orch: verified or fail-closed manual_review
        end
    end
    Orch-->>Caller: InvestigationResult + metering
```

Ключевые принципы движка:
- **Никакого парсинга UI-строк**: вход — типизированный `ParsedSnapshot` и структурированный `AgentFocus`.
- **Инструменты только чтения**: `get_business_events`, `get_payment_history`, `get_refund_history`, `get_snapshot_coverage` и терминальный `propose_resolution`. Попытка вызвать инструмент записи перехватывается и переводит дело на ручную проверку.
- **Псевдонимизация PII**: [`PrivacyAliasMap`](../backend/app/application/agent/context_builder.py) заменяет внешние ID, названия и заметки на локальные алиасы (`e1`, `p1`, `r1`).
- **Fail-closed валидация**: финальное решение о возможности взыскания принимает детерминированный [`PolicyEngine`](../backend/app/domain/policy.py), а не текст ответа модели.

## Жизненный цикл финансового действия

Сервер гарантирует строго одно активное финансовое действие на пару `(profile, entity_id)` и полную защиту от двойной отправки:

```mermaid
stateDiagram-v2
    [*] --> approved: ApproveRecoveryAction (policy + fingerprint + TTL)
    approved --> expired: RejectRecoveryAction / TTL / Policy change
    approved --> executing: ExecuteActionUseCase (atomic UPDATE + row lock)
    executing --> pending: Provider returned payment_id (+ optional confirmation_url)
    executing --> uncertain: Timeout / malformed response / process crash
    pending --> succeeded: VerifyActionUseCase (independent read)
    pending --> canceled: VerifyActionUseCase (independent read)
    uncertain --> pending: VerifyActionUseCase found payment by ops-marker
    uncertain --> succeeded: VerifyActionUseCase found succeeded payment
    uncertain --> canceled: VerifyActionUseCase found canceled payment
```

- Автоматический retry `create_payment` при `uncertain` **запрещён** архитектурно.
- Метрика `recovered_minor` увеличивается **только** после независимого подтверждения статуса `succeeded` через `VerifyActionUseCase`.
- Внешний MCP ЮKassa используется строго как **внешний клиент** через официальный Python SDK ([`mcp_client.py`](../backend/app/infrastructure/yookassa/mcp_client.py)); собственный MCP-сервер не создаётся.

## Топология развёртывания

В контейнеризированной поставке (`compose.yaml`) работают пять сервисов в двух изолированных Docker-сетях:

```mermaid
flowchart LR
    User["Оператор / Браузер"] -->|":8080 HTTP / :8443 HTTPS"| Caddy["caddy\n(edge_net)"]
    Caddy -->|"/api/*"| Backend["backend\nFastAPI + Uvicorn\n(edge_net + backend_net)"]
    Caddy -->|"/*"| Frontend["frontend\nStatic SPA Caddy\n(edge_net)"]
    Backend --> PG["postgres 17.5\n(backend_net internal)"]
    Migrate["migrate (one-shot)\nAlembic + seed\n(backend_net internal)"] --> PG
    Backend -.->|"Опционально при явном включении"| Ext["YooKassa MCP / LLM Gateway"]
```

Подробности схемы БД описаны в [database.md](database.md), контейнеризации и Caddy — в [deployment.md](deployment.md), контрактов API — в [contracts.md](contracts.md).

При переносе из SQLite реестр и бюджет получают раздельные контрольные суммы. Импортёр фиксирует их в PostgreSQL вместе с данными одной транзакцией. [Перенос из SQLite](database.md#перенос-данных-из-legacy-sqlite-опционально)

Предварительный расчёт политики читает один снимок PostgreSQL и использует доменную `compute_case_capabilities` для исходной и предложенной политики. Версию при применении проверяет `UpdatePolicy` под блокировкой профиля.

При временной недоступности PostgreSQL фоновый монитор записывает тип ошибки и повторяет чтение профилей в следующий плановый интервал.
