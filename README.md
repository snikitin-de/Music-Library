# Music Library Agent

Локальный инструмент для анализа музыкальной коллекции, поиска дублей и тегирования через beets. В веб-отчёте есть статистика, поиск по трекам, плеер с очередью, плейлисты и сравнение файлов в группах дублей.

![Главная страница «Моя медиатека» с демонстрационными данными](examples/music-library-demo.jpg)

## Возможности

- Анализ музыкальной библиотеки, статистика и автономный HTML-отчёт.
- Поиск дублей, проверка качества и вероятных несоответствий тегов.
- Прослушивание, плейлисты и редактирование тегов.
- Карантин и корзина с предварительным просмотром и подтверждением действий.
- Локальная проверка, AcoustID и дополнительное распознавание Shazam.

**По умолчанию веб-интерфейс работает в режиме проверки.** Сканирование не изменяет файлы; для записи или перемещения через интерфейс требуется режим применения изменений и подтверждение. Не публикуйте личные HTML/CSV-отчёты: они содержат пути и метаданные музыки.

📖 [Документация по приложению](DOCS.md) · [История изменений](CHANGELOG.md) · [Лицензии компонентов](THIRD_PARTY_NOTICES.md)

## Запуск из исходников

Установите Python 3.12. Из корня проекта выполните команды, подставив путь к своей библиотеке.

```powershell
python -m pip install -r requirements.txt
python scripts/report_server.py --library "D:\Music\Sorted" --open
```

При первом запуске сервер сканирует библиотеку и создаёт `reports/library.html` с CSV-отчётами. Страница доступна по [локальному адресу](http://127.0.0.1:8765/reports/library.html). Для смены папки откройте **Настройки → Источник музыки**.

## Запуск через Docker

Откройте PowerShell в корне проекта и подставьте папку, доступную Docker Desktop. Используйте тег из [Docker Hub](https://hub.docker.com/r/snikitinde/music-library/tags).

```powershell
$musicPath = 'D:\Music' # внутри находятся Library, Quarantine и Trash
$reportPath = Join-Path (Get-Location).Path 'reports'

docker run --rm -p 127.0.0.1:8765:8765 `
  --mount "type=bind,source=$musicPath,target=/music,readonly" `
  --mount "type=bind,source=$reportPath,target=/app/reports" `
  snikitinde/music-library:latest
```

Откройте [локальный отчёт](http://127.0.0.1:8765/reports/library.html). Папка музыки подключается только для чтения. Отчёты и состояние плеера сохраняются в `reports/`.

Для TrueNAS используйте `compose.yaml`: `/mnt/vault/music` подключается как `/music`, источник библиотеки — `/music/Library`. Карантин и корзина находятся рядом: `/music/Quarantine` и `/music/Trash`. Исправьте пути `/mnt/vault/...` под свой пул. Встроенный конфиг beets использует `/config/beets`; при необходимости подключите свой конфиг в `/app/beets-config.yaml`.

При первом запуске контейнер создаёт отчёт без изменения музыкальных файлов. После обновления образа сохранённый HTML пересобирается с новым интерфейсом; JSON настроек, плейлистов и несоответствий остаются в `reports`. Для обновления выполните `docker compose pull` и `docker compose up -d`. По умолчанию используется `latest`; конкретный выпуск можно закрепить через `MUSIC_LIBRARY_IMAGE=snikitinde/music-library:sha-<коммит>`.

Если старый отчёт использовал `/music` как саму библиотеку, контейнер переносит ссылки на `/music/Library`, проверив наличие каждого файла. Исходные отчёты и JSON сохраняются в `reports/source_backups/mount-*`; музыка остаётся на месте. Если пути неоднозначны или файлы недоступны, запуск останавливается до изменения отчётов.

> Пример `docker run` подключает музыку только для чтения. Для операций с файлами требуется доступ на запись. Конфигурация TrueNAS по умолчанию подключает музыку с доступом на запись и публикует порт 8765; используйте её только в доверенной сети.

## Локальная сборка Docker-образа

В PowerShell из корня проекта:

```powershell
$env:MUSIC_LIBRARY_HOST = 'D:\Music'
docker compose -f compose.local.yaml up -d --build
```

Отчёт: [http://127.0.0.1:8765/reports/library.html](http://127.0.0.1:8765/reports/library.html). Порт можно изменить через `MUSIC_LIBRARY_PORT`. Папка музыки подключается только для чтения.

## Тесты

```powershell
python -m pip install -r requirements.txt
python -m unittest discover --start-directory tests --pattern "test_*.py" --verbose
```

Тот же набор проверок выполняется в [GitHub Actions](.github/workflows/tests.yml).
