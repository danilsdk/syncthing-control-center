# Демонстрационный стенд на VPS

Стенд запускает веб-панель, FastAPI, PostgreSQL, один worker и два демонстрационных узла Syncthing на одной Linux-ВМ. Панель доступна через Caddy по HTTPS. Файлы передаются между двумя узлами в закрытой сети Docker. PostgreSQL хранит правила, состояние, историю и учётную запись администратора.

## Подготовка сервера

1. Подготовьте Linux-ВМ amd64 или arm64, Git, Python 3.12, Docker Engine с Compose и Buildx, а также Caddy как системную службу. [Docker](https://docs.docker.com/engine/install/ubuntu/) · [Caddy](https://caddyserver.com/docs/running)
2. Укажите публичный IP ВМ в DNS-записи поддомена. В группе безопасности и на хосте разрешите TCP 80/443 для Caddy. SSH на TCP 22 откройте с адресов обслуживающих участников и используйте вход по ключу. API на 8000 и nginx на 8080 привязаны к loopback. У PostgreSQL и Syncthing отсутствуют порты, опубликованные на хосте.
3. Клонируйте репозиторий в постоянную папку, например `/opt/scc`, и переключитесь на согласованный SHA с конфигурацией VPS. Выполняйте дальнейшие команды из корня этой рабочей копии. Runtime привязан к пути checkout.

## Первый запуск

Замените `scc-demo.example.org` своим DNS-именем. `prepare` сохраняет HTTPS-origin в настройках нового проекта. Последующие команды выбирают [VPS override](vps.yaml) автоматически. Существующий локальный проект сохраняет прежний режим. Для VPS используйте отдельное имя вида `scc-a4-test-<суффикс>`.

```bash
python3.12 scripts/dev_stack.py prepare --project scc-a4-test-vpsdemo01 \
  --https-origin https://scc-demo.example.org
python3.12 scripts/dev_stack.py check --project scc-a4-test-vpsdemo01
python3.12 scripts/dev_stack.py up --project scc-a4-test-vpsdemo01
python3.12 scripts/dev_stack.py status --project scc-a4-test-vpsdemo01
curl -fsS http://127.0.0.1:8080/health/ready
```

`up` собирает образы под архитектуру Docker Engine, инициализирует два отдельных тома Syncthing и запускает миграцию после готовности PostgreSQL. API и worker стартуют после миграции и готовности демо-узлов. VPS override задаёт production и единственный HTTPS-origin для API, а также перезапуск и ротацию логов долгоживущих сервисов. Файлы из `runtime/.../private` остаются на сервере.

Скопируйте содержимое [Caddyfile.example](Caddyfile.example) в конфигурацию Caddy, замените домен на тот же, что указан в `prepare`, и укажите фактический loopback-порт UI, если меняли `--ui-port`. Для отдельной ВМ со стандартной установкой Caddy проверьте и загрузите `/etc/caddy/Caddyfile`.

```bash
sudo caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
sudo systemctl enable --now caddy
sudo systemctl reload caddy
curl -fsS https://scc-demo.example.org/health/ready
python3.12 scripts/dev_stack.py admin-create --project scc-a4-test-vpsdemo01 --login admin
```

Введите пароль в терминале. Проверьте с другого устройства перенаправление HTTP на HTTPS, сертификат и вход в панель. Для защищённого запроса без сессии ожидается 401. После входа у сессионной cookie должны быть `Secure`, `HttpOnly` и `SameSite=Lax`.

На свежей установке после входа запустите в консоли браузера на вкладке панели следующий код для регистрации двух демонстрационных узлов. Браузер передаст сессионную cookie и текущий `Origin`. Запросы передают только серверные псевдонимы подключений.

```javascript
(async () => {
  if (location.protocol !== "https:") throw new Error("Откройте панель по HTTPS.");
  const session = await fetch("/api/auth/me");
  if (!session.ok) throw new Error("Сначала войдите в панель.");
  const { csrf_token } = await session.json();
  for (const name of ["demo-a", "demo-b"]) {
    const response = await fetch("/api/nodes", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf_token },
      body: JSON.stringify({ connection_ref: name, display_name: name }),
    });
    if (response.status !== 201) throw new Error(`${name}: HTTP ${response.status}`);
    console.info(`Зарегистрирован ${name}`);
  }
})();
```

Обновите страницу и убедитесь, что панель показывает по две папки каждого узла. При повторном запуске регистрации уже есть в БД. [Сценарий B5](../../docs/report/parts/b/demo.md)

## Проверка и перезапуск

- Для демонстрации воспроизведите передачу тестового файла и сравнение SHA-256 по T-02, паузу с работающей контрольной папкой по T-03 и доставку после возобновления по T-04. В стенде файловый watcher выключен. Для немедленного прогона используйте сканирование из системного сценария. [Проверки общего стенда](README.md)
- Проверьте правило через панель и дождитесь подтверждённой попытки в истории. Проверьте сохранение правил, истории, Device ID и файлов после перезагрузки ВМ и убедитесь, что работает один worker.
- Для штатной остановки выполните `python3.12 scripts/dev_stack.py down --project scc-a4-test-vpsdemo01`. Тома сохраняются. Следующий `up` поднимет тот же проект. Перед обновлением сохраните дамп PostgreSQL, копию томов Syncthing и закрытую конфигурацию runtime. Используйте тот же путь checkout и имя проекта.

В протокол приёмки запишите SHA приложения, дату, архитектуру ВМ, HTTPS-адрес, результаты проверок и хеш файла. Пароль, сессионную cookie и ключи Syncthing в протокол не включайте.
