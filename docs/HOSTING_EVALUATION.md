# Phase 1.4.2 — Hosting Evaluation: защищённый временный запуск

## Границы и выбранный вариант

Для первоначальной приёмки выбираем Windows + Cloudflare Quick Tunnel. World4You
остаётся кандидатом постоянного размещения; его тариф, постоянные Python-процессы,
reverse proxy, исходящие Telegram-соединения и потоковые ответы ещё не подтверждены.
Минимум: Python 3.11+, существующие зависимости и закрытые каталоги, один постоянный
процесс, HTTPS-прокси с Range и доступ к Telegram DC; Bot API — HTTPS 443 для
соответствующих операций, MTProto — отдельные исходящие соединения к Telegram DC.
Cloudflared требует исходящего TCP/UDP 7844. Дополнительные платные услуги не нужны.
Quick Tunnel предназначен для разработки, не имеет SLA, ограничен 200 одновременными
запросами, не поддерживает SSE; URL меняется при новом запуске. Совместимость с
длительной передачей MP3 и условия постоянной доставки медиа не подтверждены.

Ссылки на официальную документацию:
- https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/
- https://developers.cloudflare.com/tunnel/reference/origin-parameters/
- https://developers.cloudflare.com/cache/concepts/cache-control/
- https://developers.cloudflare.com/cache/reference/range-requests/
- https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app

## Минимальная защита

Локальный режим остаётся на 127.0.0.1:5173. Только явно включённый режим
`--mode mtproto-book --external --external-host <hostname>` работает на
127.0.0.1:5174. Отдельный порт предотвращает случайное открытие обычного локального
режима при работающем туннеле. Разрешён только точный hostname Quick Tunnel.
Публичная часть — исключительно оболочка Mini App и её CSS/JS. Каталог, обложка,
все аудиозапросы GET/HEAD/Range требуют действующей сессии, проверяемой до
обращения к источнику или LRU. Остальные маршруты не публикуются.

POST `/mtproto/auth` принимает исходный Telegram `initData` в теле запроса,
проверяет точные Host/Origin, HMAC-SHA256 (включая подписанные дополнительные поля),
`auth_date` и два разрешённых числовых ID. Для новой сессии срок launch data —
300 секунд, допустимое опережение времени — 30 секунд. Cookie `__Host-liska_session`
имеет Secure, HttpOnly, SameSite=Lax, Path=/, без Domain, Max-Age=86400. Сессии
случайные, хранятся только в памяти (до 16, удаляется самая старая при переполнении),
действуют 24 часа без продления и исчезают при остановке процесса. Повторный запуск
страницы с подписанными данными того же пользователя и действующей cookie может
использовать сессию, но не продлить её. Старые launch data не создают новую сессию.
Отказ входа отзывает предъявленную сессию; смена пользователя также отзывает её.
Подлинность не определяется клиентом. В HTTPS-режиме клиент ожидает авторизацию
до запроса каталога, не переходит на запасную дорожку при отказе.

Закрытые ответы содержат `Cache-Control: private, no-store`; не включать CDN cache
rules. Фактическое отсутствие кеширования и Range через туннель проверяются при
приёмке. Существующие MemorySession, MTProto, LRU 8 МиБ, каталог и MP3 не изменяются.
Токен, исходные Telegram-идентификаторы и закрытые пути не выдаются клиенту.
Это не production: нет динамической проверки членства, DRM, защиты от передачи
действующей cookie или повторного использования свежего initData, полноценного
rate limiting и поддержки всех браузерных контейнеров. Отзыв доступа — изменить
allowlist и перезапустить backend. Цель — нативный Telegram WebView; Telegram Web
в браузере может блокировать third-party cookies. Phase 1.3.3 остаётся отложен.

## Подготовка Windows

Заполнить в существующем `.env` новую строку `TELEGRAM_ALLOWED_USER_IDS=` двумя
реальными положительными числовыми ID через запятую (не username и не chat ID).
Токен существующего бота должен быть в `.env`. Не передавать ID, cookie, токен,
initData или файл `.env` в чат и Git. Не заменять существующий `.env` шаблоном.

Если ID неизвестны, оба пользователя могут отправить существующему боту разные
согласованные уникальные сообщения в личном чате. Владелец может локально прочитать
неподтверждённые обновления Bot API `getUpdates` (без offset, не менять webhook и
не запускать конкурирующий polling). В случае отсутствия обновлений или webhook
остановиться и уточнить безопасный способ получения ID. Не использовать чужих ботов
для передачи токена. Пример ниже выводит только соответствие условного текста и ID;
заменить оба маркера на реальные уникальные согласованные тексты сообщений.

```powershell
@'
import json
from urllib.request import urlopen
from dotenv import dotenv_values
markers = {'REPLACE_OWNER_MARKER', 'REPLACE_FRIEND_MARKER'}
try:
    token = dotenv_values('.env', encoding='utf-8-sig', interpolate=False)['TELEGRAM_BOT_TOKEN']
    with urlopen(f'https://api.telegram.org/bot{token}/getUpdates?timeout=0&limit=100', timeout=15) as response:
        data = json.load(response)
    for update in data.get('result', []):
        message = update.get('message', {})
        if message.get('chat', {}).get('type') == 'private' and message.get('text') in markers:
            print(message['text'], message['from']['id'])
except Exception as exc:
    print('Could not read updates:', type(exc).__name__)
'@ | .\.venv\Scripts\python.exe -
```

Сначала выполнить автоматизированные проверки, не открывая туннель:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v
.\.venv\Scripts\python.exe tests\browser_external_smoke.py
```

При наличии ранее установленного Playwright/Chromium второй сценарий ожидает 4 PASS.
Для регрессии обычного браузера запустить привычный локальный сервер на 5173 и в
другом терминале `python tests/browser_smoke.py` через `.venv`. При ошибках не
открывать внешнюю книгу. Синтетические проверки не подтверждают реальный WebView.

## Внешняя приёмка — только после успешных локальных тестов

Убедиться в наличии необходимых прав на тестовые записи. Не предоставлять внешнюю
книгу до прохождения проверок доступа; начать с проверок без выдачи аудио.
В первом терминале убедиться, что 5174 свободен, затем открыть временный туннель
на пока не работающий backend. Никогда не направлять туннель на порт 5173.

```powershell
if (Get-NetTCPConnection -LocalPort 5174 -State Listen -ErrorAction SilentlyContinue) { throw 'Port 5174 must be unused' }
cloudflared tunnel --url http://127.0.0.1:5174
```

Во втором терминале из корня репозитория подставить полученный адрес (без пути):

```powershell
$TunnelUrl = 'https://REPLACE.trycloudflare.com'
$TunnelHost = ([uri]$TunnelUrl).DnsSafeHost
.\.venv\Scripts\python.exe scripts\serve_static.py --mode mtproto-book --external --external-host $TunnelHost
```

Ожидаются 23 зарегистрированные дорожки и сообщение `Protected Quick Tunnel mode`.
Не переопределять Host на loopback и не ослаблять проверку при несовместимости.
В третьем терминале с тем же `$TunnelUrl` проверить отказ до подключения бота:

```powershell
curl.exe -sS -D - -o NUL "$TunnelUrl/mtproto/catalog.json"
curl.exe -sS -D - -o NUL "$TunnelUrl/mtproto/cover"
curl.exe -sS -I "$TunnelUrl/mtproto/audio/1.mp3"
curl.exe -sS -D - -o NUL -H 'Range: bytes=0-31' "$TunnelUrl/mtproto/audio/1.mp3"
curl.exe -sS -D - -o NUL "$TunnelUrl/.env"
curl.exe -sS -D - -o NUL "$TunnelUrl/library/sapiens/catalog.json"
```

Первые четыре — 403 с no-store, последние два — 404. При любом другом результате
остановить туннель и выяснить причину. Затем в @BotFather `/setmenubutton`, выбрать
существующего бота, указать URL с `/mtproto/`, название `liska-reads`. Владелец
открывает Mini App кнопкой, проверяет обложку, 23 дорожки, воспроизведение,
перемотку, смену главы, восстановление позиции при закрытии/повторном открытии
в пределах того же origin. Только после этого приглашённый слушатель повторяет
проверки. Обычный браузер без авторизации не должен получить книгу. Если имеется
третий тестовый аккаунт, проверить отказ подлинному ID вне allowlist; иначе этот
случай подтверждён только синтетическими автоматизированными тестами.

Если доступен Network inspector реального Telegram WebView, выполнить из
авторизованной страницы запросы к первой дорожке, не извлекая cookie или initData:

```javascript
const r = await fetch('./audio/1.mp3', {headers: {Range: 'bytes=0-31'}, cache: 'no-store'});
console.log(r.status, r.headers.get('Content-Range'), r.headers.get('Content-Length'),
  r.headers.get('Cache-Control'), r.headers.get('CF-Cache-Status'), (await r.arrayBuffer()).byteLength);
```

Ожидаются 206, `bytes 0-31/размер`, 32, no-store, не HIT и 32 байта. Проверить
HEAD (200, полный размер, без тела) и невалидный Range `bytes=999999999999-`
(416, `Content-Range: bytes */размер`). После успешного авторизованного Range
повторить анонимные curl-проверки: 403, без выдачи кешированного содержимого.
Если инспектор недоступен, воспроизведение/перемотка проверяют функциональность,
но точные заголовки внешнего авторизованного ответа остаются непроверенными.
Не отправлять в отчёт headers Cookie, Set-Cookie, тела auth или приватные данные.

Завершение: Ctrl+C сначала cloudflared, затем backend. При новом адресе обновить
BotFather. Смена origin меняет область localStorage; CloudStorage — Phase 1.4.4.

## Фактические проверки и статус

- Windows: владелец подтвердил `cloudflared version 2026.12.0`.
- Изолированная среда: 15/15 новых Python-тестов PASS (реальный HTTP handler и
  loopback, синтетические данные и заглушки импорта MTProto/Telegram транспорта);
  6/6 исходных тестов конфигурации PASS; синтаксис Python и JavaScript PASS.
- 6/6 изолированных сценариев клиентских модулей в Node VM с имитацией DOM,
  fetch и progress helper PASS; Node.js не нужен для проекта.
- Новый browser_external_smoke.py проверен синтаксически; навигация Chromium
  в среде разработки блокируется политикой ERR_BLOCKED_BY_ADMINISTRATOR.
- Полная регрессия Windows, реальный HTTPS Range, cookie в Telegram WebView и
  функциональная приёмка обоими пользователями не выполнены. Постоянное размещение
  не выбрано; Phase 1.4.2 остаётся в работе.
