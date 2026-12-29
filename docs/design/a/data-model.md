# Модель данных A0.1 — 0.1.0-draft

Реализована в A0.3: `app.models` и миграция `a003_initial_schema`. Семантика — в
[контракте](../../contracts.md) и [D-01–D-05](mvp-decisions.md).
Семь таблиц остаются достаточными; серверные подключения/секреты находятся в конфигурации.

## Общие правила

Все PK — UUID, созданные приложением. История — `timestamptz` (UTC на выводе).
Счётчики — `bigint>=0`; версии — `integer>=1`. Перечисления — text + CHECK,
чтобы миграции не зависели от изменения PostgreSQL enum-типа.
Все поля NOT NULL, кроме явно отмеченных `?`. created_at/updated_at ставит сервер;
updated_at обновляется триггером для app_users/managed_nodes/folders/sync_rules,
включая raw SQL. UUID создаёт приложение через uuid4, серверного UUID-default нет.
Объекты узлов и папок не удаляются через MVP API; выключение/отсутствие сохраняет историю.

```mermaid
erDiagram
    managed_nodes ||--o{ folders : owns
    folders ||--o{ sync_rules : schedules
    folders ||--o{ command_executions : commands
    sync_rules o|--o{ command_executions : optional_live_reference
    app_users o|--o{ command_executions : manual_requester
    managed_nodes ||--o{ sync_events : events
    folders o|--o{ sync_events : optional_context
    managed_nodes ||--o{ status_snapshots : observations
    folders o|--o{ status_snapshots : optional_scope
```

## app_users

| Поле | Тип/ограничение |
|---|---|
| id | UUID PK |
| login | varchar(64), unique; нормализованная ASCII запись `[a-z0-9_.-]{1,64}` |
| password_hash | text; только поддерживаемый хеш, никогда не DTO |
| is_active | boolean, default true |
| role | administrator или operator, default operator, максимум один administrator |
| created_at, updated_at | timestamptz |
| last_login_at? | timestamptz |

Первый администратор создаётся bootstrap A2, операторов создаёт администратор.
Подписанная cookie не требует таблицы сессий. Активность и роль проверяются в БД.
Удаление пользователя с историей команд — RESTRICT, деактивация доступна административно.

## managed_nodes

| Поле | Тип/ограничение |
|---|---|
| id | UUID PK |
| display_name | varchar(80), не пустая после trim |
| connection_ref? | varchar(64), unique, ключ серверной настройки или NULL у узла службы A23 |
| enabled | boolean, default true |
| syncthing_device_id? | text; ожидаемый внешний ID после успешной регистрации |
| api_status | text, enum ApiStatus из OpenAPI, default unknown |
| last_checked_at?, last_seen_at? | timestamptz; последняя любая / успешная проверка |
| source_start_time_raw? | text; точный startTime без усечения точности |
| source_session_id? | char(64), lowercase hex |
| source_stream_anchor? | jsonb: id, точный time_raw, fingerprint; null для legacy/неподтверждённого источника |
| last_event_id | bigint, default 0 |
| created_at, updated_at | timestamptz |

CHECK: raw/session оба null либо оба заполнены; при пустой сессии курсор равен 0.
last_seen_at <= last_checked_at, если оба заполнены. last_seen_at не обновляется
при ошибке API. Ожидаемый Device ID не заменяется молча при identity_mismatch.
Коллектор меняет session/cursor/anchor атомарно с пакетом sync_events и маркером
границы под блокировкой узла. Непустой anchor требует сессию и ровно три поля
с ограничениями типов/формата; id находится в диапазоне 1..2^63-1, как в DTO
(ck_managed_nodes_stream_anchor). Legacy-сессия
без anchor сохраняется, но не доказывает непрерывность нового чтения.
Несколько папок одного экземпляра не создают несколько managed_nodes.

Миграция a101_stream_anchor после неизменённой a003_initial_schema добавляет
nullable JSONB и разрешает SourceContinuityLost. Старые курсоры и история
сохраняются. Downgrade отказывается удалять уже записанные ориентиры или
переименовывать неопределённую границу в рестарт. Порядок перехода —
[D-01, редакция 2](d01-stream-continuity.md).

## folders

| Поле | Тип/ограничение |
|---|---|
| id | UUID PK |
| node_id | UUID FK managed_nodes, ON DELETE RESTRICT |
| syncthing_folder_id | varchar(255), локальный внешний ID |
| label | varchar(80), отображаемая подпись, не физический путь |
| present | boolean; false при исчезновении из успешно прочитанной конфигурации |
| actual_paused? | boolean, последнее прочитанное поле конфигурации |
| config_observed_at? | timestamptz |
| runtime_state?, runtime_observed_at? | text / timestamptz |
| need_bytes?, pull_errors? | bigint>=0 |
| topology_mode?, topology_device_ids?, topology_observed_at? | text, text[], timestamptz |
| runtime_error_code?, runtime_error_at? | text, timestamptz; пара ошибки чтения реализации A12 |
| created_at, updated_at | timestamptz |

UNIQUE(node_id,syncthing_folder_id); UNIQUE(id,node_id) для составных ссылок истории.
config_observed_at и actual_paused оба null либо оба заполнены.
runtime_state/runtime_observed_at аналогично. Ошибка опроса не стирает старые поля.
desired_paused, active_rule_id и is_stale вычисляются для DTO, не являются колонками.
Исчезнувшая папка сохраняет UUID, правила и историю; команды ей не отправляются.
Миграция A12 добавляет nullable-колонки. Для существующих записей связи становятся
известны после опроса. Коллектор сохраняет наблюдение за составом папки вместе
с остальными данными той же проверки. Ошибка чтения очереди сохраняет последнее
успешное состояние в БД. API показывает отсутствие текущей очереди и код ошибки.

## sync_rules

| Поле | Тип/ограничение |
|---|---|
| id | UUID PK |
| folder_id | UUID FK folders, ON DELETE RESTRICT |
| timezone | varchar(64), IANA; проверяется приложением |
| days_mask | smallint, 1..127; бит 0 — понедельник, бит 6 — воскресенье |
| start_time, end_time | time without time zone; секунды/доли равны 0 |
| enabled | boolean, default true |
| version | integer>=1, default 1 |
| created_at, updated_at | timestamptz |

CHECK(start_time <> end_time). Partial UNIQUE(folder_id) WHERE enabled IS TRUE.
БД также отвергает секунды/доли и PostgreSQL-значение `24:00`, отсутствующее в HH:MM.
Days DTO — массив уникальных ISO-дней; преобразование: сумма `1 << (day-1)`.
Маска исключает неоднозначный порядок и дубликаты в БД. Пустой набор запрещён.
IANA timezone проверяется приложением по zoneinfo, не нестабильным SQL CHECK.
PATCH/DELETE используют expected_version и общую advisory-блокировку папки;
version не сбрасывается. Правило со всеми pending-командами изменяется под тем же ключом.

## command_executions

| Поле | Тип/ограничение |
|---|---|
| id | UUID PK |
| node_id, folder_id | составной FK (folder_id,node_id) -> folders(id,node_id), RESTRICT |
| source | text: rule / manual |
| rule_id? | UUID FK sync_rules, ON DELETE SET NULL |
| rule_version? | integer>=1, версия исходного правила |
| rule_snapshot? | jsonb: RuleSnapshot, содержит исходный rule_id и все параметры |
| requested_by? | UUID FK app_users, RESTRICT; обязателен для manual |
| idempotency_key? | UUID; обязателен для manual |
| desired_paused | boolean, обе цели для явно принятой ручной команды |
| manual_mode? | text, set, disable_rule или override. null у прежнего resume |
| manual_rule_id?, manual_rule_version? | UUID снимка и ожидаемая версия до изменения |
| override_expires_at? | timestamptz, срок временного исключения |
| status | text, enum ExecutionStatus, default pending |
| observed_paused?, restart_required? | boolean |
| source_session_id? | char(64), lowercase hex |
| created_at | timestamptz, время принятия намерения |
| sent_at?, verified_at?, completed_at? | timestamptz |
| error_code? | varchar(80), безопасный enum причины из контракта/реализации |

CHECK/индексы:

- source=rule: snapshot/version заполнены, requested_by/idempotency_key пусты.
  rule_id может стать null после удаления; snapshot остаётся неизменяемым.
- source=manual: прежние rule_id/version/snapshot пусты, requested_by/key заполнены.
  Режим set допускает обе цели с пустыми полями правила. disable_rule и override
  хранят отдельную ссылку-снимок и ожидаемую версию. У override срок строго позже
  created_at. Legacy resume сохраняет desired_paused=false и пустые новые поля.
  UNIQUE(requested_by,idempotency_key) WHERE source='manual'.
- На одно правило и ожидаемую версию приходится одно временное исключение.
  Актуальность определяется активной версией правила и полуинтервалом
  [created_at, override_expires_at). Старые записи остаются в истории.
- pending: completed_at и error_code пусты; verified_at пусто.
  Терминальные статусы имеют completed_at. cancelled имеет sent_at=NULL.
  applied имеет sent_at/verified_at, совпадающий observed_paused,
  restart_required=false, непустую source_session_id и пустой error_code.
  Для applied с режимом override verified_at строго раньше override_expires_at.
  Позднее наблюдение может храниться в unknown.
  failed/unknown/cancelled требуют error_code.
- created_at <= sent_at <= completed_at для заполненных полей;
  created_at <= verified_at <= completed_at; verified_at не раньше sent_at.
- Partial UNIQUE(folder_id) WHERE status='pending': одна незавершённая попытка папки.
- Индексы (node_id,completed_at), (folder_id,created_at), (rule_id,created_at).

Связь snapshot/version/актуальной записи проверяет сервис. После удаления правила
сохраняется исходный ID в snapshot. Ошибка/отмена не увеличивают confirmed-команды.
Повтор отправки после пересчёта создаёт новую попытку с новым UUID. Повтор того же
API-запроса по ключу возвращает исходную запись. Терминальная строка не переводится
обратно в pending. Миграция a130 сохраняет существующие попытки. Порядок отката
и фиксации версий описан в [контракте A13](pause-contract.md).

## sync_events

| Поле | Тип/ограничение |
|---|---|
| id | UUID PK |
| node_id | UUID FK managed_nodes, RESTRICT |
| folder_id? | вместе с node_id составной FK -> folders(id,node_id), RESTRICT |
| kind | text: source / gap / restart |
| source_session_id | char(64), lowercase hex |
| source_event_id? | bigint>=1, только kind=source |
| event_type | varchar(80); внешний тип или HistoryGap/SourceRestarted/SourceContinuityLost |
| occurred_at? | timestamptz; для source обязателен |
| received_at | timestamptz |
| payload_summary | jsonb; только разрешённые поля Event.payload_summary |

UNIQUE(node_id,source_session_id,source_event_id) WHERE kind='source'.
CHECK: source_event_id заполнен только для source; kind=source требует occurred_at.
Локальные gap/restart имеют source_event_id=NULL и не занимают номера источника.
SourceContinuityLost имеет kind=restart, но не утверждает доказанный рестарт.
Неизвестная папка события допускает folder_id=NULL; произвольные пути не сохраняются.
JSONB CHECK требует object и только ключи from_id/to_id/state/previous_session_id;
проверка значений и фильтрация содержимого выполняются DTO/коллектором.
Индекс (node_id,received_at), (folder_id,received_at).
Маркер gap содержит включительные from_id/to_id; from_id<=to_id проверяется сервисом.

## status_snapshots

| Поле | Тип/ограничение |
|---|---|
| id | UUID PK |
| node_id | UUID FK managed_nodes, RESTRICT |
| folder_id? | вместе с node_id составной FK -> folders(id,node_id), RESTRICT |
| scope | text: node / folder |
| observed_at | timestamptz, время получения результата проверки |
| success | boolean, успешна ли именно эта проверка |
| error_code? | varchar(80) |
| actual_paused?, runtime_state? | boolean / text |
| need_bytes?, pull_errors? | bigint>=0 |

CHECK: scope=node требует folder_id=NULL и пустые folder-поля;
scope=folder требует folder_id. success=true требует error_code=NULL,
success=false — непустой error_code и пустые измеренные folder-поля.
Для folder-наблюдения success=true достаточно валидного чтения конфигурации;
runtime-поля могут отсутствовать (например, paused). Ошибка отдельного runtime
показывается собственным неуспешным folder-наблюдением и не обнуляет node success.
Коллектор создаёт ровно одно node-наблюдение за один завершённый node-probe.
Индексы (node_id,scope,observed_at), (folder_id,observed_at).
Аналитика доступности фильтрует строго scope=node.

## file_uploads

| Поле | Тип/ограничение |
|---|---|
| folder_id, id | Составной PK, FK folders с CASCADE, ID загрузки из 16 hex-символов |
| owner_id | UUID FK app_users с RESTRICT |
| filename, temporary_name | Нормализованное имя и служебное имя публикации |
| size, sha256 | Размер 1–15 МиБ и ожидаемый SHA-256 файла |
| binding | Дайджест утверждённого сопоставления копии и каталога |
| data | bytea, принятые части до публикации |
| updated_at, published_at? | Момент последнего принятого запроса и момент публикации |

Запись привязана к владельцу и разрешению для конкретной папки. Принятые
байты сохраняются до атомарной публикации. После неё data пусто, а
остальные поля служат для безопасного повтора запроса. Для чтения
опубликованной версии хеш сверяется с текущим файлом. Миграция
a150_file_gateway добавляет таблицу, откат удаляет её, сохраняя уже
опубликованные файлы на выделенном томе.

## delivery_versions и delivery_recipients

a160_delivery_tracking создаёт связанные таблицы истории A16. Версия хранит
UUID разрешённой копии, дайджест её назначения, имя файла, размер, SHA-256,
источник, возможную предыдущую версию, моменты обнаружения и завершения,
срок и требуемый вид подтверждения. Для каждой зарегистрированной веб-
публикации в одной папке хранится одна версия по upload_id. Активная запись
уникальна по папке, назначению и имени файла. История сортируется по времени
обнаружения и UUID.

Для версии и Device ID получателя хранится один статус с признаком
обязательности, временем наблюдения и временем первого подтверждения через
Syncthing. Отсутствие связи и устаревшие данные сохраняют прежнее
подтверждение. Отдельная миграция не меняет истории команд и квитанции A15.
Откат удаляет таблицы A16. Файлы и настройки Syncthing хранятся отдельно.

## Проверки A0.3

Сценарии ниже проверены на отдельной PostgreSQL 18.6; воспроизведение —
[a03-runbook.md](a03-runbook.md). Коллектор/исполнитель ещё не реализованы:
атомарность проверяется прямой транзакцией, переходы состояний остаются сервису.

1. Применить/откатить/повторно применить миграцию на отдельной PostgreSQL.
2. Две конкурентные вставки enabled-правила: остаётся одно.
3. Повтор source-события отвергается, тот же номер в новой сессии принимается.
4. Ошибка транзакции пакета не продвигает курсор managed_nodes.
5. Удаление rule не удаляет command_executions и сохраняет snapshot.
6. Command/snapshot/event не связывается с папкой другого node_id.
7. Node/folder-наблюдения и неизвестные значения не смешиваются.
8. Недопустимые состояния команд и дубли manual-ключа блокируются ограничениями.

Часть семантики обеспечивается сервисом; перечисление CHECK не является
обещанием проверить межтабличные условия одним SQL-выражением.
Частичный unique — [механизм PostgreSQL](https://www.postgresql.org/docs/current/indexes-partial.html).


## Доступ к папкам A17

| Таблица | Данные |
|---|---|
| folder_grants | PK из UUID пользователя и папки. Четыре независимых boolean для статуса, чтения, загрузки и управления |
| access_audit | UUID записи, UUID автора и объекта, UTC-время, фиксированное действие, результат, необязательный UUID затронутого оператора. Идентификаторы сохраняются при удалении учётных записей |
| notification_preferences | PK из UUID получателя и папки. Явное включение доставки и порог задержки в секундах |
| notification_deliveries | UUID уведомления, UUID получателя, папки и события, вид, статус, счётчик попыток и UTC-время. Уникальность получателя, папки, вида и события подавляет повторную постановку |

Миграция `a170_folder_access` назначает единственному прежнему пользователю роль
администратора. Исторический экземпляр с несколькими аккаунтами A2 остаётся
закрытым до явного восстановления администратора. Откат A17 останавливается
при настроенных операторских правах, подписках или нескольких аккаунтах с оператором.
Одиночный оператор без назначений деактивируется, поскольку A2 считает единственный
активный аккаунт администратором. Для возврата рабочего стенда с операторами
используется резервная копия до миграции.

## A18 · Регистрации локальных служб

Миграция `a180_device_agent` добавляет две таблицы. `device_agents` хранит
разрешённые Folder ID данной регистрации, ожидаемый Device ID, дайджесты приглашения
и учётных данных, сроки подтверждения и отзыва, время контакта и последний снимок.
Частичный уникальный индекс разрешает одну неотозванную регистрацию на Device ID.

`device_agent_commands` хранит состояние, цель, срок действия, выдачу разрешения
и наблюдённый результат. Ключ `agent_id, command_id` связывает повтор запроса с
конкретной попыткой. Частичный уникальный индекс ограничивает число одновременно
выданных или ожидающих команд одной на регистрацию. Изменения сериализуются
блокировкой строки регистрации. Обновление сохраняет таблицы A0–A17. Откат A18
удаляет журнал команд и регистрации A18.

## A19 · Прямые передачи и сверки на устройствах

`direct_folders` хранит режим, ревизию, UUID регистрации источника загрузки
и утверждённые регистрации получателей с их HTTPS origins. Отсутствие строки
сохраняет поведение A15. Смена режима сериализуется с A15 и A16 той же блокировкой
папки. Прежние версии получают `ended_at`.

`direct_transfers` хранит хеш краткоживущего одноцелевого билета, UUID папки,
пользователя, регистрации и версии, ревизию, origin браузера, метод и метаданные
файла. В таблице нет столбца содержимого. После истечения билеты удаляются при
следующей выдаче. `delivery_versions.device_only` отличает версии прямого режима
от версий серверной копии. В `delivery_recipients` отдельно хранятся аренда
сверки, результат, время первого и последнего совпадения и регистрация, от которой
получено последнее совпадение. Смена режима или отзыв регистрации сбрасывает
актуальность проверок без изменения исторического времени.

Миграция `a190_direct_files` сохраняет старые версии A16. Её откат удаляет
метаданные прямых версий и их сверок. Локальные файлы остаются на устройствах.

## A23 · Связь службы и узла

Миграция `a230_agent_registry` добавляет индексированный внешний ключ
`device_agents.node_id → managed_nodes.id` с RESTRICT. У одной копии сохраняется
уникальная пара `node_id, syncthing_folder_id`. Разные регистрации могут
последовательно ссылаться на один узел. Частичный уникальный индекс A18 допускает
только одну неотозванную регистрацию на Device ID.

Для действующих подтверждённых регистраций обновление находит единственное
совпадение или добавляет узел с пустым `connection_ref`. Неоднозначные регистрации
остаются без привязки. Кэш новых узлов заполняется при следующем наблюдении.
Откат сохраняет узлы службы, UUID копий и историю. Он отключает эти узлы
и назначает им служебные псевдонимы `archived-<UUID>` для старой схемы.
Повторное обновление после такого отката не активирует архивные узлы.
Перед откатом сохраните резервную копию для полного восстановления связей.

## Журнал настройки общей папки

Миграция `a290_provisioning` после `a230_agent_registry` добавляет
`provisioning_attempts`. Одна строка соответствует одной попытке шага на
одном узле. Уникальна пара UUID операции и номера попытки. Позиция шага
при повторе сохраняется. UUID владельца и узла остаются историческими
идентификаторами. Для работы нужны действующие разрешения вне журнала.

До отправки фиксируются действие, Folder ID, контрольная сумма плана,
снимок выбранных сторон и время UTC. В снимке используются идентификаторы
выбора и отпечатки расположения и объекта файловой системы. Пути, имена
файлов, ключи Syncthing и служебные токены не сохраняются.

Статусы `started` и `unknown` требуют сверки перед продолжением.
`rejected` означает отмену до отправки, `changed` требует нового просмотра.
Только `verified` содержит контрольную сумму наблюдаемого состояния.
Статус относится к конфигурации, а не к содержимому файлов.
Откат миграции удаляет журнал. До отката сохраните его вместе с резервной
копией БД. Настройки Syncthing при миграции не меняются.

## A24 · Наблюдение за локальными версиями

Миграция `a240_local_inventory` следует за `a290_provisioning`. Таблица
`device_inventories` хранит один снимок для пары UUID папки в `direct_folders`
и регистрации в `device_agents`. Удаление родительской строки удаляет снимок.
Ревизия, одноразовое задание и время его выдачи ограничивают запись.
Время наблюдения задаёт центр. В JSONB сохраняются только имена, размеры,
SHA-256 и отметки незавершённого чтения. Байты файлов, абсолютные пути,
ключи и локальные идентификаторы файловой системы остаются на устройстве.

В режиме `device_only` запись в `delivery_versions` может иметь источник
`local`. Она использует то же ограничение уникальности активного имени,
что и веб-публикация. Каждая новая версия получает собственные строки
`delivery_recipients` без прежних подтверждений. Откат A24 удаляет снимки
и задания обхода. История версий и файлы на устройствах сохраняются.

### A25. Правила папки

Миграция a250_delivery_goals добавляет direct_goal_rules с ключом
(folder_id, revision), автором, временем UTC, ревизией режима хранения,
списком обязательных устройств и интервалом до срока. У версий без правила
delivery_versions.goal_revision остаётся NULL. Номер применённого правила
читается вместе с UUID папки. При откате теряются правила и ссылка на них,
срок и обязательные участники уже созданных версий сохраняются.

### A34. История условий конкретной версии

После `a250_delivery_goals` миграция `a340_delivery_revisions` добавляет
`delivery_goal_revisions`. Первичный ключ состоит из UUID версии и номера
ревизии. Частичный уникальный индекс допускает одно исходное задание
со сроком и обязательными получателями на версию. Новые строки хранят
автора, UTC, вид подтверждения, срок и список обязательных Device ID.
Для автоматических заданий хранится и номер правила папки. При удалении
версии удаляются её ревизии. Закрытие версии при замене файла сохраняет их.

Прежние условия помечены как `legacy`. Откат удаляет журнал ревизий,
сохраняя действующие условия и первые подтверждения получателей.
[Расчёт исходного результата и сводки](delivery-revisions.md).
