# PaymentOps Autopilot

Рабочее место для сверки обязательств бизнеса с платёжной историей. Видно, какой этап оплачен, где зависла попытка, почему возникла предполагаемая переплата и какую сумму допустимо предложить к оплате. Для каждого решения доступны исходные доказательства, для каждого исполнения — согласие и проверенное состояние.

![Финансовый обзор синтетической студии](docs/screens/overview.jpg)

## Локальный запуск

Проверено на macOS с Python 3.13, Node.js 25 и локальным Chrome. Для браузерной части нужен Node.js не ниже 22.14. Из корня чистой копии выполните:

```sh
umask 077
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
npm --prefix frontend ci
npm --prefix frontend run build
.venv/bin/python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8787
```

Откройте [локальное приложение](http://127.0.0.1:8787). Сервер сам создаст SQLite в var/paymentops.sqlite и загрузит студию и мастерскую. Ключи для этого режима не нужны. Источник обозначен FIXTURE. Оба профиля используют фиксированное время синтетического финансового среза, а журнал оператора записывает действительное время. Задайте PAYMENTOPS_DB с путём к новому файлу, чтобы провести отдельную репетицию. Для разработки интерфейса работает Vite с командой `npm --prefix frontend run dev` и сервером API на порту 8787.

## Что проверить за три минуты

1. В студии запустите сверку. У BR-1048 два успешных платежа по 5 100 ₽ относятся к одному этапу. Граф показывает основание проверки переплаты. У BR-1049 по 5 100 ₽ приходятся на два согласованных этапа. Оба этапа закрыты.
2. Откройте дело BR-1042. Две старые попытки на 7 500 ₽ отменены. Новая подтверждённая смета — 6 900 ₽. Откройте доказательства и выберите «Расследовать». С отключённой моделью результат помечен RULES.
3. Согласуйте точную сумму и исполните действие. После создания состояние pending. В синтетическом профиле смоделируйте оплату покупателем, затем нажмите «Проверить у источника». В обзоре появятся 6 900 ₽ валовых подтверждённых оплат после действий.
4. Переключитесь в мастерскую. У заказов собственные этапы, источники и очередь. Через «Интеграции» можно создать пустой профиль, загрузить CSV, сопоставить поля и подтвердить импорт. Новый профиль начинает в режиме наблюдения. Настройте его политику перед финансовыми действиями.

## Реальный тестовый магазин

Владелец создаёт отдельный онлайн-магазин в тестовом режиме, затем выпускает MCP-токен в разделе «Интеграция → Доступы к магазину». При выпуске токен виден один раз. Сохраните его в закрытом серверном окружении как YOOKASSA_MCP_TOKEN. Токен MCP может выпустить Владелец или Управляющий. Если блока «Токены для MCP-сервера» нет, проверьте в тестовом магазине «Настройки → Онлайн-касса»: отправка чеков должна быть отключена. [Тестовый магазин](https://yookassa.ru/docs/support/merchant/payments/implement/test-store) · [Выпуск токена MCP](https://yookassa.ru/developers/payment-acceptance/integration-scenarios/mcp-server/configuration)

Скопируйте .env.example в закрытый .env.local. Для первичной диагностики укажите PAYMENTOPS_TEST_SHOP_ID и установите PAYMENTOPS_TEST_READS=1 после разрешения владельца. Диагностический клиент выполняет только чтения. Переменные для этой команды должны присутствовать в окружении процесса. Контракт и команда приведены в [руководстве по провайдерам](docs/providers.md).

Для рабочего места магазина установите PAYMENTOPS_SOURCE=LIVE_TEST, PAYMENTOPS_PROFILE, PAYMENTOPS_TEST_HISTORY_START в ISO 8601 UTC и PAYMENTOPS_OPERATOR_PASSWORD (минимум 16 символов). Флаг PAYMENTOPS_DEDICATED_STORE_FULL_HISTORY=1 подтверждает выделенный магазин и охват финансовой истории с его начала. Поддерживается один магазин на базу. Сервер открывает отдельную var/test-shop.sqlite без синтетических платежей. При открытии браузера имя оператора — operator.

```sh
umask 077
.venv/bin/python -m uvicorn backend.app.main:app --env-file .env.local --host 127.0.0.1 --port 8787
```

Начните в shadow с импорта обезличенных тестовых обязательств и сверки. Для конкретной тестовой операции владелец отдельно разрешает запись. Лишь затем включаются PAYMENTOPS_TEST_WRITES и assisted. Финальное согласие в карточке фиксирует этап, редакцию и точную сумму. Оплату покупатель подтверждает на странице ЮKassa. При пустой истории доступность get_payment по реальному ID можно проверить после появления разрешённого тестового платежа.

## Модель расследований

Основное подключение DeepSeek V4.1 Flash проходит через Timeweb Cloud AI Gateway. В «ИИ-сервисы → AI Gateway → Подключение» выберите модель и скопируйте значение `model` в `TIMEWEB_MODEL`. Во вкладке «API-ключи» выпустите ключ шлюза и сохраните на сервере в `TIMEWEB_AI_TOKEN`. После согласования бюджета укажите сумму в рублях в `PAYMENTOPS_AI_LIMIT_RUB` и включите `PAYMENTOPS_ALLOW_PAID_AI=1`. Приложение показывает рублёвую оценку отдельно от прежних долларовых запусков. Платёжный профиль FIXTURE подходит для первой проверки модели без ЮKassa. [Панель Timeweb](https://timeweb.cloud/my/cloud-ai/gateway) · [Серверные параметры и лимит](docs/providers.md)

## Автономный запуск ядра без веб-интерфейса (Headless CLI)

Агентное ядро и прикладные сценарии работают напрямую через CLI без FastAPI и браузера:

```sh
.venv/bin/python -m backend.app.presentation.cli overview --profile studio
.venv/bin/python -m backend.app.presentation.cli scan --profile studio
.venv/bin/python -m backend.app.presentation.cli investigate --profile studio --case-id ob:BR-1042:full
.venv/bin/python -m backend.app.presentation.cli approve --profile studio --case-id ob:BR-1042:full --revision 2 --amount-minor 690000
.venv/bin/python -m backend.app.presentation.cli execute --profile studio --action-id <action_id>
.venv/bin/python -m backend.app.presentation.cli settle --profile studio --action-id <action_id>
.venv/bin/python -m backend.app.presentation.cli verify --profile studio --action-id <action_id>
```

Ключ `--db /path/to/file.sqlite` позволяет запускать изолированные репетиции.

## Воспроизводимые проверки

```sh
.venv/bin/python -m pytest -q backend/tests
npm --prefix frontend test
npm --prefix frontend run build
.venv/bin/python -m evaluations.open_regression --seed 42
.venv/bin/python -m evaluations.blind --open --modes A --seeds 17 23 41 --output /tmp/paymentops-open-rules.json
.venv/bin/python -m evaluations.score /tmp/paymentops-open-rules.json --open
.venv/bin/python -m tests.browser_journey
```

Набор `backend/tests` включает автоматические AST-тесты архитектурных границ (`test_architecture.py`), тесты домена и политики, единого агентного движка, headless Use Cases/CLI, SQLite-миграций и локального транспорта официального MCP SDK. Браузерная проверка (`tests.browser_journey`) требует установленного Playwright и поднимает собственный сервер на свободном порту с временной синтетической базой (по умолчанию Chrome; для Chromium укажите `--channel chromium`). Открытая колода K1–K10 проверяет классификацию, допустимые предложения и точность сумм. Для слепой оценки A/B/C вход и ключ ответов готовит независимый оценщик. [Протокол эксперимента](docs/evaluation.md)

В репозитории локально проверены домен, политика, единый агентный движок, headless CLI, SQLite-хранилище, клиент официального MCP SDK на сервере в памяти, адаптеры LLM на mock transport и сборка/тесты UI. Проверка реального тестового магазина (`https://mcp.yookassa.ru`), фактического качества ответов платной LLM (Timeweb / DeepSeek / OpenAI) и измерение времени оператора требуют разрешённых серверных секретов и отдельных прогонов. Доказательная база для промышленной эксплуатации и конкурсный допуск оцениваются отдельно.

Последний локальный прогон и границы проверки зафиксированы в [протоколе приёмки](docs/acceptance.md). В разделе «Аналитика» доступны причины инцидентов и сценарная экономика с вводимыми предположениями. Карточка дела позволяет выгрузить обезличенные доказательства.

## Для разработки

[Карта для агентов](AGENTS.md) · [Архитектура](docs/architecture.md) · [Контракты](docs/contracts.md) · [Безопасность](docs/security.md) · [Двусторонняя сверка](docs/reconciliation.md) · [Интерфейс](docs/interface.md)
