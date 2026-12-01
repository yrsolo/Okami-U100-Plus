# Реальная прошивка

Идентификация provisioning: **yubot-ywls 1.6.0**. Дополнительные версии: app.afw 4.00.26, app_server 3.0.9, voice 3.0.0.0; штатный daemon сообщает 2.1.

## Технический архив

[Скачать технический архив U100 Plus 1.6.0 (ZIP, 2702 байта)](https://storage.yandexcloud.net/extra/okami-u100-plus/u100-plus-1.6.0-hardware-v1.zip)

В `board.json` указаны идентификаторы платы и процессора из Device Tree реального робота. В `partitions.json` приведены смещения, размеры и размер блока стирания всех пяти разделов. В `HARDWARE.md` собраны характеристики и ограничения системы. Архив предназначен для сравнения устройств. Сырой образ включает персональные данные конкретного экземпляра и хранится у владельца.

SHA-256 архива — `7d59ef9ba143dc692326bf8cfcfed28e84bc318311bf17ca8ae7d1da66e0a0c1`. После скачивания в PowerShell выполните `Get-FileHash .\u100-plus-1.6.0-hardware-v1.zip` и сравните результат.

## Разделы flash

| Раздел | Смещение | Размер | Назначение |
| --- | --- | --- | --- |
| mtd0 | 0x0000000 | 1 МиБ | U-Boot |
| mtd1 | 0x0100000 | 64 КиБ | Device Tree |
| mtd2 | 0x0110000 | 3 МиБ | Linux |
| mtd3 | 0x0410000 | 6 МиБ | rootfs, SquashFS |
| mtd4 | 0x0a10000 | 22464 КиБ | data, JFFS2 |

/ — read-only SquashFS. /root — отдельный read-write JFFS2 из mtd4. Overlay не обнаружен. Пути /root/firmware/arobot на исследованном устройстве нет. /tmp и /run — tmpfs.

Полные 32 МиБ прочитаны через mtd0ro–mtd4ro. Для каждого раздела совпали SHA-256 до чтения, у локальной копии и после чтения. Копия сделана до постоянной установки SSH. Дамп памяти других контроллеров отдельно не получался.

## Загрузка

~~~text
BusyBox init
  /etc/inittab
  /etc/init.d/rcS
  /etc/init.d/S70user
  /root/etc/init.d/S??*
~~~

В /root запускаются voice, time, power, usb, app_server, hoslam, wifi, network, ap, ygclient и daemon. Штатный /etc/init.d/0S50dropbear не соответствует шаблону S??*. Для SSH добавляется собственный /root/etc/init.d/S98okami-dev-ssh.

S01time при загрузке устанавливает дату 2019-09-01. На работающем устройстве время затем было корректным. При проектировании автономного TLS нельзя полагаться на верные часы сразу после включения.

В inittab есть respawn /etc/autologin на ttyS2. Физическое подключение UART и распиновка не проверялись.

## Основные программы

| Путь | Размер, байт | Роль |
| --- | --- | --- |
| /root/app_server/wifi_app_server_grit | 104760 | Обработчик команд и мост к SLAM |
| /root/hoslam/demo_rplidar | 10477148 | SLAM, карты и связь с управлением |
| /root/yg/ygclient | 1029752 | Облачный клиент и provisioning |
| /root/app_server/daemon | 17096 | Контроль процессов и восстановление |
| /root/app_server/rescue | 43272 | Аварийный стек, AP и сервис 7777 |
| /root/bin/debug_server | 22552 | UART debug |
| /root/bin/wifi_debug_server | 23752 | Wi-Fi debug, TCP 1202 |
| /usr/sbin/dropbear | 203744 | SSH 2017.75 |

Три основные программы app_server, SLAM и ygclient побайтно совпали с ранее исследованными файлами родственного Redmond. Полный образ Redmond имеет другую разметку и не подтверждён как совместимый для прошивки U100+. Живой daemon отличается от старого base-filesystem daemon; его поведение исследовано отдельно.

## Взаимодействие

~~~text
ygclient → SysV IPC → wifi_app_server_grit → SysV IPC → demo_rplidar
                                                   → TCP 9999: карты
~~~

Обнаружены шесть очередей и пять сегментов shared memory. Ключи создаются через ftok; числовые msqid нельзя переносить между запусками. Штатные приложения работают с UID 0.

Поток карт использует hosl, теги map/traj/cp/cac, little-endian длину и сумму байтов. Этот поток не принимает обычные команды уборки. [Декодер](../okami_local/maps.py) работает офлайн; [захват](../okami_local/capture_maps.py) передаёт ноль прикладных байтов.

## Идентификация штатного SSH

~~~text
Dropbear 2017.75
MD5     72c3310e84f175a7bd09e478f1c12ca9
SHA-256 4384269322e256de64f34cbff3d3a9f08735f86e5a4a27daff3997ad3dcbff06
~~~

Установщик проверяет известный Dropbear; неизвестный бинарник не запускается. Совместимость RSA/SHA1 включается только в соединении клиента с закреплённым ключом этого робота.
