# PaymentOps Autopilot

Самостоятельный продукт сверяет коммерческие обязательства с платежами в обе стороны. Решение о взыскании принимает сервер по подтверждённым данным. Декабрьская разработка имеет собственную фактическую историю. Вопрос допуска на конкурс владелец решает отдельно. Утверждённые 11 спецификаций находятся в соседнем репозитории PaymentOps-research под меткой specs-v1.0.

## Первая итерация

1. Провести сверку по двум независимым профилям и объяснить разницу между двумя оплатами одного этапа и исполнением двух этапов.
2. Пройти путь от подтверждённой новой цены до согласования, исполнения и независимого наблюдения на маркированном тестовом источнике.
3. Проверить UI, изоляцию, повторные запросы и восстановление после перезапуска. Живой MCP и платная модель требуют разрешённых серверных доступов.

## Ответственность

Интегратор владеет API, SQLite, миграциями, финансовым исполнением и объединением. Агент A отвечает за MCP и внешние транспорты, B за правила сверки, данные и расследования, C за frontend. Интегратор ведёт D (безопасность и надёжность) и E (замеры и приёмка). Каждый ведёт отдельную рабочую копию и ветку codex/, проверяет свою часть и коммитит каждое законченное изменение с понятным заголовком. Общий контракт меняется через интегратора. Закрытые задания и ключ ответов остаются у независимого оценщика вне рабочих копий разработки.

Соглашение групп о первой вертикали находится в [контрактах](docs/contracts.md). Секреты доступны только серверу. Фактический статус провайдера, действие, платёж и его подтверждение отображаются отдельно. Публикация и использование реальных данных требуют разрешения владельца.

После каждого выполненного для владельца развёртывания проверь rollout и один раз вызови fire_confetti, если инструмент доступен. Если его нет, отметь проверенное развёртывание символом 🎉.

## Архитектура и границы слоёв

Проект построен как модульный монолит из 5 слоёв с автоматической проверкой границ через AST ([тест архитектурных границ](backend/tests/test_architecture.py)):

1. **Domain** ([backend/app/domain/](backend/app/domain/__init__.py)) — чистая бизнес-логика без сети, HTTP, SQLite, LLM и `os.environ`: денежная арифметика (`Money`), типизированный срез (`ParsedSnapshot`), двусторонняя сверка (`reconcile`), политика взыскания (`PolicyEngine`).
2. **Application** ([backend/app/application/](backend/app/application/ports.py)) — независимые порты (`ports.py`), единый агентный движок (`agent/orchestrator.py`) и прикладные Use Cases (`use_cases/`). Не зависит от конкретных инфраструктурных адаптеров и FastAPI.
3. **Infrastructure** ([backend/app/infrastructure/](backend/app/infrastructure/config.py)) — единая точка чтения `os.environ` (`config.py`), SQLite UoW/репозитории (`persistence/`), локальный провайдер (`fixture/`), клиент официального MCP ЮKassa (`yookassa/`), адаптеры LLM и рублёвый/долларовый бюджет (`llm/`). Собственный MCP-сервер не создаётся.
4. **Presentation** ([backend/app/presentation/](backend/app/presentation/cli.py)) — тонкий FastAPI HTTP-адаптер (`http/`), standalone headless CLI (`cli.py`) без FastAPI/UI и React-интерфейс (`frontend/`).
5. **Bootstrap** ([backend/app/bootstrap/](backend/app/bootstrap/container.py)) — composition root (`AppContainer`), фоновый `MonitoringWorker` и фасад совместимости ASGI ([backend/app/main.py](backend/app/main.py)).

## Где менять реализацию

| Задача | Точка входа и проверка |
| --- | --- |
| Домен, деньги, сверка и политика | [Деньги](backend/app/domain/money.py), [модели](backend/app/domain/models.py), [сверка](backend/app/domain/reconciliation.py), [политика](backend/app/domain/policy.py), [тесты домена и политики](backend/tests/test_domain_policy.py), [тесты сверки](backend/tests/test_domain.py) |
| Единый агентный движок | [Оркестратор](backend/app/application/agent/orchestrator.py), [контракты и бюджет](backend/app/application/agent/contracts.py), [типизированный контекст](backend/app/application/agent/context_builder.py), [инструменты чтения](backend/app/application/agent/tools.py), [валидатор](backend/app/application/agent/validator.py), [тесты агента](backend/tests/test_agent_engine.py) |
| Прикладные сценарии и порты | [Порты](backend/app/application/ports.py), [DTO](backend/app/application/dto.py), [сканирование](backend/app/application/use_cases/scan.py), [расследование](backend/app/application/use_cases/investigate.py), [согласование](backend/app/application/use_cases/approvals.py), [исполнение и проверка](backend/app/application/use_cases/execution.py), [рабочее место](backend/app/application/use_cases/workspace.py), [headless-тесты](backend/tests/test_use_cases_headless.py) |
| Конфигурация, SQLite и провайдеры | [Настройки](backend/app/infrastructure/config.py), [SQLite и миграции](backend/app/infrastructure/persistence/sqlite.py), [репозитории](backend/app/infrastructure/persistence/repositories.py), [FIXTURE и профили](backend/app/infrastructure/fixture/sample_data.py), [MCP SDK клиент](backend/app/infrastructure/yookassa/mcp_client.py), [тестовый магазин](backend/app/infrastructure/yookassa/live_gateway.py), [LLM и бюджет](backend/app/infrastructure/llm/providers.py), [тесты инфраструктуры](backend/tests/test_infrastructure.py) |
| Сборка, мониторинг, HTTP и CLI | [Контейнер](backend/app/bootstrap/container.py), [мониторинг](backend/app/bootstrap/worker.py), [ASGI фасад](backend/app/main.py), [маршруты HTTP](backend/app/presentation/http/routes.py), [схемы HTTP](backend/app/presentation/http/schemas.py), [headless CLI](backend/app/presentation/cli.py), [тест пути](backend/tests/test_workflows.py), [тест магазина](backend/tests/test_testshop.py) |
| Интерфейс оператора | [Навигация](frontend/src/workspace.tsx), [типы](frontend/src/model.ts), [детали дела](frontend/src/detail.tsx), [путеводитель по UI](docs/interface.md) |
| Архитектура, приёмка и оценка | [AST-границы](backend/tests/test_architecture.py), [браузерный тест](tests/browser_journey.py), [протокол A/B/C](docs/evaluation.md), [слепой раннер](evaluations/blind.py), [открытая регрессия](evaluations/open_regression.py) |

Основной внешний маршрут модели — Timeweb AI Gateway с рублёвым бюджетом и консервативным лимитом резервирования на запрос. Контракт транспорта, отказ без полномочий и совместимость старой аналитики проверяет [тест Timeweb](backend/tests/test_timeweb.py). Секрет и выбор модели настраиваются на сервере по [руководству провайдеров](docs/providers.md).

Рабочие команды (включая headless CLI `python -m backend.app.presentation.cli`) описаны в [README](README.md). При изменении статуса, политики, происхождения или формата денег обновляй [контракт](docs/contracts.md), [архитектуру](docs/architecture.md) и [границы безопасности](docs/security.md) вместе с тестом. Миграции применяются автоматически при старте. Не помещай в Git базы, секреты, закрытую выборку и персональные данные. Перед разбором результата устанавливай его происхождение и проверяй команду воспроизведения.
