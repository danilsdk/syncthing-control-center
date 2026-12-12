# Подключение существующих экземпляров Syncthing

Рабочий профиль запускает UI, API, один worker и отдельную базу PostgreSQL.
SCC обращается к уже настроенным экземплярам Syncthing через закрытую сеть.
API и UI SCC публикуются на loopback, PostgreSQL доступен внутри Docker.

## Подготовка и запуск

Из корня проекта выполните команды. Нужен Compose с поддержкой `!override`
и Linux Docker Engine, как для демонстрационного стенда.

```powershell
python scripts/managed_stack.py prepare
python scripts/managed_stack.py up
python scripts/managed_stack.py admin-create --login admin
python scripts/managed_stack.py status
```

После `prepare` в `runtime/scc-managed-local/private/connections.json` находится
пустой JSON-объект подключений `{}`. Заполните его перед
`up`. На Linux каталог `private` принадлежит оператору (0700), а сам файл
должен читаться непривилегированным процессом контейнера (например, режим 0644
внутри закрытого каталога). На Windows ограничьте доступ к каталогу своим
пользователем. Конфигурация читается при каждом запуске процессов. Для
применения изменений выполните `down` и затем `up`. База и частные файлы
сохраняются. Для одновременных установок укажите отдельные `--project`,
`--port` и `--ui-port` при подготовке.

У каждой записи есть псевдоним, подпись, HTTP(S)-адрес GUI Syncthing, API-ключ
и `expected_device_id`. Сверьте полный Device ID на самом устройстве. Укажите
адрес, доступный из контейнеров API и worker, включая DNS и маршруты VPN.
HTTP подходит для закрытого защищённого канала. Для HTTPS сертификату должен
доверять контейнер SCC.

При привязке GUI/API к loopback Syncthing проверяет сетевое имя запроса.
В этом режиме имя `host.docker.internal` может приводить к
`upstream_auth_error` даже с действующим ключом. Для SCC в Docker используйте
адрес GUI/API в закрытой сети или VPN, доступный из контейнеров API и worker.
Проверяйте доступ к REST API из контейнера перед регистрацией.
[Проверка имени и настройка GUI/API в документации Syncthing](https://docs.syncthing.net/users/faq.html#why-do-i-get-host-check-error-in-the-gui-api)

```json
{
  "studio-laptop": {
    "display_name": "Ноутбук студии",
    "base_url": "https://syncthing.example.invalid",
    "api_key": "ЗАМЕНИТЕ_КЛЮЧОМ_SYNCTHING",
    "expected_device_id": "AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA"
  }
}
```

Чтобы разрешить SCC менять паузу на узле, добавьте `"allow_commands": true`
к его записи. Папки и обмен между устройствами настраиваются в Syncthing.

## Регистрация и отключение

Откройте UI на `http://127.0.0.1:8082`. До появления мастера подключения
используйте API с административной сессией. Для POST и PATCH передавайте
разрешённый `Origin` и `X-CSRF-Token` из ответа входа.

1. `GET /api/connections` возвращает псевдонимы, подписи и `allow_commands: true`
   для подключений с разрешёнными командами. Если поля нет, доступен только просмотр.
2. `POST /api/nodes` принимает `connection_ref` и `display_name`. SCC сверяет
   Device ID и сохраняет обнаруженные папки. Повтор регистрации возвращает
   `409 connection_already_registered`.
3. `GET /api/nodes/{node_id}` возвращает идентичность, состояние связи и
   разрешение команд. `GET /api/nodes/{node_id}/folders` возвращает экземпляры
   папок узла.
4. `PATCH /api/nodes/{node_id}` с `{"enabled": false}` прекращает наблюдение
   и выполнение новых команд. Запись узла, история и папки остаются.
   Уже отправленная команда может завершиться. Для возобновления на том же
   устройстве включите запись обратно. Если Device ID сменился, отключите
   старую запись, сверьте новое устройство и подготовьте новый псевдоним.
   История старой записи остаётся привязана к прежней идентичности.

В режиме наблюдения существующие API правил и ручного возобновления могут
принимать запросы. Worker блокирует отправку команды и фиксирует
`write_not_allowed`, если для правила или ручной операции потребовалась запись.
