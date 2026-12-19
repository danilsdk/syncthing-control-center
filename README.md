# Syncthing Control Center

**Веб-панель для управления синхронизацией папок по расписанию.** Администратор видит,
на каком узле папка стоит на паузе, когда откроется следующее окно и подтвердил ли
Syncthing применение команды. Расписание работает и при закрытой вкладке.

[Запустить стенд](#локальный-стенд) · [Посмотреть интерфейс](#интерфейс) · [Цель продукта](docs/design/a/product.md) · [План пилота #35](https://github.com/danilsdk/syncthing-control-center/issues/35) · [Начать задачу](#для-разработчиков-и-агентов)

## Что работает в MVP

В демонстрационной сборке один администратор, два узла Syncthing и две общие
папки. Можно поставить на паузу одну папку на первом узле и проверить, что
обмен в контрольной папке продолжается.

- **Папки.** Панель показывает доступность узла, состояние папки, ошибки и время последнего наблюдения.
- **Правила.** Для каждой папки на конкретном узле можно включить одно недельное расписание с часовым поясом. После перезапуска исполнитель заново вычисляет, открыто ли окно сейчас.
- **История.** События, снимки состояния и попытки команд помогают отличить подтверждённую паузу от потери связи. Отключение правила сохраняет текущую паузу. Возобновить обмен можно отдельной командой.
- **Аналитика.** За выбранный период видны доля подтверждённых команд и доля успешных проверок API.

## К чему идём

**«На каких компьютерах к началу занятия уже есть последняя версия файла?»**
В пилоте пользователь положит файл в обычную общую папку через Проводник или Finder
либо загрузит его через панель. Для каждого устройства панель покажет версию,
время проверки и причину задержки, если её удалось установить.

В базовом стенде ниже файлы передаёт Syncthing между двумя контейнерами.
Две разработки для следующего этапа вынесены в отдельные PR.

| Разработка | Что проверяем |
| --- | --- |
| [Вкладка «Файлы» · PR #33](https://github.com/danilsdk/syncthing-control-center/pull/33) | Загрузку в выделенную подпапку на `demo-a`, чтение серверной копии и наблюдение версии через Syncthing. |
| [Собственные узлы · PR #52](https://github.com/danilsdk/syncthing-control-center/pull/52) | Подключение существующих экземпляров Syncthing в отдельном профиле. По умолчанию доступно наблюдение, команды разрешаются явно. |

[Сценарий пилота и критерии приёмки](docs/design/a/product.md) объясняют, когда
достаточно сведений Syncthing и когда нужно проверить содержимое на самом устройстве.

## Интерфейс

![Экран «Правила» с недельным расписанием, ближайшими окнами и последней подтверждённой попыткой](docs/report/parts/b/evidence/01-rule.png)

[Экраны и действия](frontend/design.md) · [Пример потери связи](docs/report/parts/b/evidence/03-offline.png) · [Аналитика стенда](docs/report/parts/b/evidence/07-analytics-compose.png)

Для знакомства с интерфейсом без Docker подойдут Node.js 24 и npm 10+.
Из корня репозитория выполните следующие команды.

```sh
cd frontend
npm ci
npm run dev:mock
```

Откройте адрес из вывода Vite и нажмите «Войти». Поля уже заполнены.
В этом режиме панель работает с тестовыми данными и пропускает проверку пароля.

## Локальный стенд

Нужны Python 3.12 и Docker Engine для Linux-контейнеров с Compose и Buildx.
На Windows подходит Docker Desktop в режиме Linux. Выполняйте команды из корня
репозитория. Здесь `python` запускает Python 3.12.

```sh
python scripts/dev_stack.py prepare
python scripts/dev_stack.py check
python scripts/dev_stack.py up
python scripts/dev_stack.py admin-create --login admin
python scripts/dev_stack.py status
```

1. При первом запуске задайте пароль в терминале и войдите в [панель](http://127.0.0.1:8080) под именем `admin`. На следующих запусках достаточно `up`.
2. **Зарегистрируйте оба узла** на новой установке. Контейнеры уже работают, но в панели ещё нет записей об их папках.

   <details>
   <summary>Регистрация demo-a и demo-b через API локального стенда</summary>

   После входа откройте консоль разработчика на вкладке локальной панели.
   Сценарий запрашивает текущую сессию и регистрирует два серверных псевдонима.
   Ключи Syncthing вводить не нужно.

   ```javascript
   (async () => {
     if (location.origin !== "http://127.0.0.1:8080") throw new Error("Проверьте адрес стенда");
     const session = await fetch("/api/auth/me");
     if (!session.ok) throw new Error("Сначала войдите в панель");
     const { csrf_token } = await session.json();
     for (const name of ["demo-a", "demo-b"]) {
       const response = await fetch("/api/nodes", {
         method: "POST",
         headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf_token },
         body: JSON.stringify({ connection_ref: name, display_name: name }),
       });
       if (response.status === 409 && (await response.json()).error?.code === "connection_already_registered") continue;
       if (response.status !== 201) throw new Error(name + " HTTP " + response.status);
     }
   })();
   ```

   </details>

3. Обновите страницу. В разделе «Папки» у обоих узлов должны появиться `scc-a4-shared` и `scc-a4-control`.
4. Создайте для `scc-a4-shared` на `demo-a` окно вне текущего времени. Дождитесь подтверждения паузы в истории. Отключите правило и возобновите папку вручную.

Для остановки с сохранением данных выполните `python scripts/dev_stack.py down`.
Настройки и секреты остаются в `deploy/compose/runtime/scc-a4-dev/`. Для публичного HTTPS
используйте [инструкцию VPS](deploy/compose/VPS.md).

## Как устроен стенд

```mermaid
flowchart LR
    UI["React · TypeScript · Vite"] --> API["FastAPI"]
    API --> DB[("PostgreSQL")]
    Worker["Один worker<br/>Наблюдения и правила"] --> DB
    API --> Adapter["Адаптер Syncthing"]
    Worker --> Adapter
    Adapter --> A["demo-a"]
    Adapter --> B["demo-b"]
    A <-->|Файлы| B
```

API и worker обращаются к Syncthing через [единый адаптер](backend/app/syncthing_adapter/).
Worker собирает наблюдения, применяет правила и проверяет результат повторным чтением.
PostgreSQL хранит настройки и историю. Файлы лежат в томах Syncthing.
API-ключи остаются на сервере.

## Для разработчиков и агентов

Начните с [контекста продукта](docs/design/a/product.md) и [инструкций проекта](AGENTS.md).
Вводные разделы исходных документов описывают этап планирования. Реализацию сверяйте
с кодом целевой ветки, [журналами](docs/agent-log/) и [PR](https://github.com/danilsdk/syncthing-control-center/pulls).

| Что нужно | Где искать |
| --- | --- |
| Выбрать задачу и проверить зависимости | [План #35](https://github.com/danilsdk/syncthing-control-center/issues/35), [описания задач](docs/agent-tasks.md), [карточки](.harness/tasks/) |
| Уточнить поведение MVP | [Требования F-01–F-10](docs/requirements.md), [решения по спорным сценариям](docs/design/a/mvp-decisions.md), [архитектура](docs/architecture.md) |
| Проверить интерфейсы | [Контракты](docs/contracts.md), [OpenAPI](docs/design/a/openapi.json), [модель данных](docs/design/a/data-model.md) |
| Запустить проверки | [Работа с задачами и CI](docs/harness.md), [Compose](deploy/compose/README.md), [нативный стенд Syncthing](deploy/syncthing/README.md) |

Проект вырос из [курсовой работы](syncthing_coursework_mvp_plan.md) по направлению
«Прикладная информатика». За интеграцию и данные отвечает A / playerboom,
за автоматизацию, интерфейс и инструменты разработки — B / danilsdk.
