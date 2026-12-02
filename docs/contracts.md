# Контракт операторского рабочего места

Сервер и UI одного origin. Синтетическое демо использует FIXTURE. Отдельно запускаемый сервер выделенного тестового магазина использует LIVE MCP. Денежные поля — целые минимальные единицы валюты, время — ISO 8601 UTC. Идентификаторы дел и финансовых действий всегда ограничены профилем.

GET /api/workspace/{profile} возвращает JSON с profiles (массив {id,name}), profile (studio или workshop), mode, cases, obligations, activity, actions, metrics, integrations, policy, csrf_token. Дело содержит id, entity_id, title, kind, severity (high/medium/low), disposition (collect/review/observe/clear), currency, due_minor, paid_minor, balance_minor, revision, stage, explanation, evidence (массив {id,label,detail}). Обязательство содержит id, entity_id, title, stage, due_minor, paid_minor, currency, revision. История activity содержит id, at, kind, message. Действие содержит id, case_id, amount_minor, currency, status, provider_id. Статусы approved, executing, uncertain, pending, succeeded, canceled, expired. Интеграции — массив {name,status,detail}. Метрики — объект {exposure_minor, recoverable_minor, recovered_minor, currency}. Массивы допустимы пустыми.

Все POST под /api/workspace/{profile}, ответ содержит обновлённое рабочее место. Передать X-CSRF-Token из GET и cookie сессии. /scan принимает пустой объект. /cases/{id}/approve принимает {revision,amount_minor,currency}. /actions/{id}/execute и /actions/{id}/verify принимают пустой объект. /actions/{id}/fixture-settle моделирует действие покупателя только на FIXTURE. Повтор исполнения не создаёт другой платёж. Ошибка содержит detail. GET /api/health проверяет доступность сервера.

## Поддерживаемые операции

| Метод и путь относительно /api/workspace/{profile} | Вход | Результат |
| --- | --- | --- |
| POST /profiles | id, name, business_type (studio или workshop) | Новая пустая синтетическая область в режиме shadow. Переключение через общий список профилей. |
| POST /import | rows, до 200 записей с entity_id, title, stage, amount_minor, currency, due_at с часовым поясом, revision. Для живого магазина дополнительно earliest_payment_at. | Оператор заверяет редакцию сметы. Импорт атомарен. Та же запись без изменений допускает повтор, противоречивые редакции приводят к 409. |
| POST /policy | mode (shadow, assisted или monitor), limit_minor | Новая версия правил отзывает предыдущие неисполненные согласия. |
| POST /cases/{id}/investigate | {} | Расследование, структурированное предложение, выбранные чтения и учёт использования. Повтор неизменённого успешного расследования переиспользует его результат. |
| POST /actions/{id}/reject | {} | Отзывает собственное неисполненное согласие оператора. |

GET /api/config отдаёт default_profile и mode. В тестовом магазине список профилей содержит только настроенную область. Источник обозначается LIVE MCP, успешность чтения отражается отдельно в integrations. Поля csrf_token, полная ссылка подтверждения и секреты отсутствуют в журнале событий. На отказ схемы сервер возвращает 422, на недоступное дело 404, на отсутствие полномочия 403, на неполные или изменённые финансовые факты 409, на ошибку чтения внешней истории 503. Входные типы определены в [inputs.py](../backend/app/inputs.py), типы клиента — в [model.ts](../frontend/src/model.ts).

В рабочем месте payments содержит только проекцию id, status, amount_minor, currency, entity_id, stage. Граф и типизированный отчёт находятся в каждой строке обязательства и дела. Список cases содержит открытые отклонения, успешно сверенные этапы остаются доступны в obligations. Поле verified_at обновляется независимым чтением внешней записи. Код происхождения FIXTURE, MOCK, REPLAY или LIVE MCP принадлежит данным. Сохранённый синтетический снимок сохраняет происхождение FIXTURE.

В usage расследования поля estimated_microrub и estimated_microusd содержат целую оценку в миллионных долях валюты, доступную для конкретного провайдера. billing_currency указывает валюту расчёта. metrics.model_cost_by_currency возвращает отдельные итоги по RUB и USD. Значение null означает неполную статистику. Для старых записей без обозначения валюты действует историческое правило USD. Поля model_cost и model_cost_microusd продолжают представлять долларовые данные. Модель и фактический источник расследования доступны в карточке и в «Интеграциях».
