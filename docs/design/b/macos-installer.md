# Установка SCC на Mac с Apple Silicon

## Установка и удаление

Загрузчик рассчитан на macOS 13 и новее. Тестовый образ проверен на macOS 26.1.

1. Откройте DMG в Finder и перетащите `SCC.app` в «Программы».
2. Извлеките образ и откройте установленный SCC. Мастер откроется в браузере
   по локальному адресу. Выберите роль. Центр создаёт владельца в мастере,
   второй компьютер подключается по приглашению.
3. При необходимости включите «Запускать SCC при входе в систему» в мастере.
   Разрешение на фоновый запуск можно проверить в «Системных настройках» →
   «Основные» → «Объекты входа и расширения». При отказе доступен ручной запуск.

Для обновления остановите SCC из мастера, замените приложение в Finder и
откройте его. Если путь изменился, первый запуск обновит распознанную запись
автозапуска SCC. Данные центра и устройства сохраняются. Для удаления
отключите автозапуск, остановите SCC в мастере и переместите приложение
в Корзину.

Профиль центра, база и комплектный профиль Syncthing хранятся в
`~/Library/Application Support/SCC Local`. Служба второго компьютера
использует свои данные в домашнем каталоге. Установочный образ содержит
чистую программу и зависимости. Удаление приложения через Finder сохраняет
профили и файлы, в том числе данные ранее установленного Syncthing.

## Сборка для проверки

На Mac с Apple Silicon запустите штатную сборку A22 из актуальной исходной
ветки, включающей #146. Понадобятся Python 3.12, Node.js, npm, Apple Command
Line Tools и сеть. Выберите новую папку для результатов вне репозитория.

```sh
python3.12 scripts/harness.py setup
mkdir -p "$HOME/SCC-build"
.venv/bin/python .harness/check_macos_bundle.py --output "$HOME/SCC-build/SCC-macOS-arm64.tar.gz"
git rev-parse HEAD
```

Возьмите SHA-256 из строки `Verified SCC-macOS-arm64.tar.gz` успешной
проверки. После подстановки этого значения соберите локальный образ.

```sh
.venv/bin/python deploy/macos/package.py build \
  "$HOME/SCC-build/SCC-macOS-arm64.tar.gz" "$HOME/SCC-build/SCC-macOS-arm64-test.dmg" \
  --sha256 "$SCC_KIT_SHA256"
```

Локальная сборка получает ad-hoc подпись. Она предназначена для проверки на
Mac, где была собрана. Обычная установка из загруженного извне образа
проверяется на подписанном и нотарифицированном выпуске в #87.

Нативный загрузчик вызывает Python из комплекта с `-I -B -S` и передаёт
управление существующему мастеру. Повторное открытие использует его
блокировку профиля и текущий локальный сеанс. Запись входа остаётся
пользовательской LaunchAgent с `RunAtLoad`, без запроса прав администратора
из приложения. Адаптер пути обновляет только точное совпадение с форматом
записи SCC, заданным переносимым комплектом.

## Подпись и нотарификация выпуска

На подписывающем Mac нужны сертификат **Developer ID Application** с
доступным закрытым ключом, инструменты `notarytool` и `stapler` и профиль
notarytool в связке ключей. Подготовьте профиль через `xcrun notarytool
store-credentials` по инструкции Apple. Значения учётных данных передаются
на подписывающей машине. В журнал выпуска входят идентификаторы заявок и хеши.

```sh
security find-identity -v -p codesigning

.venv/bin/python deploy/macos/package.py build \
  "$HOME/SCC-build/SCC-macOS-arm64.tar.gz" "$HOME/SCC-build/SCC-macOS-arm64.dmg" \
  --sha256 "$SCC_KIT_SHA256" --build-number "$SCC_BUILD_NUMBER" \
  --identity "$SCC_DEVELOPER_ID" --notary-profile "$SCC_NOTARY_PROFILE"

xcrun stapler validate "$HOME/SCC-build/SCC-macOS-arm64.dmg"
spctl --assess --type open --context context:primary-signature "$HOME/SCC-build/SCC-macOS-arm64.dmg"
shasum -a 256 "$HOME/SCC-build/SCC-macOS-arm64.dmg"
```

Сборка сверяет хеш архива и манифест переносимого комплекта. Затем подписывает
вложенные программы и библиотеки Mach-O. После этого она пересчитывает
манифест, включая хеш двоичного файла Syncthing, и запечатывает его подписью
приложения. Проверяются подписи компонентов, целостность приложения,
архитектура и запуск комплектных программ. В режиме выпуска подписанные
`SCC.app` и DMG отправляются в Apple. Билеты прикрепляются и проверяются.
При отклонении заявки используйте `xcrun notarytool log` с идентификатором
заявки и тем же профилем связки.

[Упаковка ПО для Mac](https://developer.apple.com/documentation/xcode/packaging-mac-software-for-distribution) · [Нотарификация](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution)

## Приёмка

Сверьте подпись и манифест установленной копии. Автоматическая проверка
создаёт временные домашние каталоги, копирует `SCC.app` из образа и использует
Launch Services. Для неё требуется активная GUI-сессия Mac. Chromium
устанавливается на этапе `scripts/harness.py setup`.

```sh
.venv/bin/python deploy/macos/package.py verify /Applications/SCC.app
.venv/bin/python -m unittest discover -s tests/e2e/ui/macos
.venv/bin/python tests/e2e/ui/macos/check_finder.py "$HOME/SCC-build/SCC-macOS-arm64-test.dmg"
```

В отдельной тестовой учётной записи проверьте два входа в macOS. Включите
автозапуск, выйдите из сеанса и войдите. Затем отключите автозапуск в мастере
и повторите вход. Проверьте системный отказ в разрешении и ручное открытие
после отказа. Замерьте время от двойного клика до мастера и от выбора роли
до панели. После обновления и удаления проверьте владельца, Device ID и
папки на демонстрационных данных. Для чистого Mac, скачанного подписанного
DMG и проверки Gatekeeper используйте бланк #87.

[Бланк приёмки](../../templates/local-install-acceptance.md) · [Приёмка #87](https://github.com/danilsdk/syncthing-control-center/issues/87)
