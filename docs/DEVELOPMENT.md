# Разработка панели и ARM-помощника

Для двух параллельных направлений действует [контракт обычного приложения и Deep Lab](PARALLEL_DEVELOPMENT.md).

ПК: Python 3.11+, зависимости requirements.txt. UI — локальные HTML/CSS/JavaScript, без CDN и обязательного frontend build. Backend — стандартный HTTP-сервер Python и уже проверенный Paramiko-клиент.

## Сборка помощника

На Ubuntu / WSL Ubuntu:

~~~bash
sudo apt-get update
sudo apt-get install gcc-arm-linux-gnueabihf
~~~

В каталоге проекта:

~~~bash
python3 tools/build_agent.py
~~~

На Windows после подготовки компилятора в WSL Ubuntu:

~~~powershell
python tools/build_agent.py
~~~

Результат — .local/agent/okami-agent и .local/agent/okami-agent.json с SHA-256. Рабочий бинарник статический, ARMv7 hard-float. Проверенная сборка GCC 13.3 занимает 349340 байт; на реальном Cortex-A7 с Linux 4.14.14 она запущена. Измеренный пик RSS диагностического процесса — примерно 752–800 КиБ.

Испытательный вариант --testing получает отдельное имя okami-agent-test. SSH-транспорт не устанавливает его на робот. Дамп прошивки, библиотеки стенда и инструменты кросс-компиляции не входят в публичный Git.

## Разделение компонентов

| Компонент | Назначение |
| --- | --- |
| native/okami-agent.c | Ограниченный JSON-lines протокол, диагностика и штатные clean/pause/dock через IPC |
| okami_control/transport.py | Закреплённый SSH-ключ, доставка помощника, один долгоживущий exec-сеанс |
| okami_control/controller.py | Модель подключения и состояния; адаптер транспорта можно заменить |
| okami_control/ledger.py | Журнал идентификаторов команд; неизвестный результат не повторяется автоматически |
| okami_control/map_stream.py | Один поток карт, проверка framing/checksum, общий кэш для UI |
| okami_control/server.py | API только на 127.0.0.1, проверка Host/Origin и токена для POST |
| okami_control/static/ | Интерфейс, canvas карты и панель диагностики |

## Телеметрия проверенной сборки

app_server SHA-256: 8e323cfe110e4aa78d680b34c6c26a4276ada7869d58f49de64c0440fa551f6c. В коде проверяется полный MD5 бинарника 0afa5c641d1ce08bfa2f37a595d96461.

report_robot_state передаёт структуру по адресу 0x4395c длиной 0x5c. Поля uint32: состояние +0x00, вентилятор +0x04, вода +0x08, заряд +0x0c, ошибка +0x10, площадь +0x24, время +0x28. Пауза читается отдельно по адресу 0x43e18, инициализация — 0x43e08. Для согласованности структура читается дважды; при различии снимок не выдаётся как валидный. Другие области памяти не читаются.

Нельзя переносить эти адреса на другую прошивку. При изменении прошивки панель следует остановить, повторно проверить идентичность и карту полей.

## Проверки

~~~powershell
python -m pip install -r requirements-s3.txt
python -m unittest discover -s tests -v
node --check okami_control/static/app.js
~~~

Отправка команд возвращает queued, а подтверждение по состоянию хранится отдельно. Проверка кадров настоящего app_server на стенде и цикл clean/pause/clean/dock на роботе пройдены. Владелец подтвердил запуск, паузу и возврат. GUI включает команды при --enable-commands. [Подробности опыта](experiments/desktop-control.md).
