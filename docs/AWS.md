# Резервная установка через Amazon S3

Основной способ — [локальная установка без AWS](SSH_QUICKSTART.md). S3 остаётся резервным вариантом, если робот не может скачать файл с ПК по LAN. После установки SSH выполнение скриптов идёт по LAN.

Подготовьте Python, ADB и .local/config.json по шагам 1–2 основной инструкции. AWS используется в upload для размещения пакета, в bootstrap для одного скачивания роботом и в cleanup для удаления пакета. Команды shell, run и info работают без AWS.

~~~powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-s3.txt
~~~

Установите актуальную AWS CLI v2. Для входа через браузер нужна версия не ниже 2.32:

~~~powershell
aws login --profile okami
aws sts get-caller-identity --profile okami
~~~

Создайте отдельный частный бакет с уникальным именем:

~~~powershell
$bucket = "okami-ssh-" + [guid]::NewGuid().ToString("N")
aws s3 mb "s3://$bucket" --region us-west-2 --profile okami
$bucket
~~~

В .local/config.json добавьте выведенное имя как s3_bucket, us-west-2 как s3_region и okami как aws_profile.

У профиля должен быть доступ к выбранному бакету: s3:ListBucket, s3:PutObject, s3:GetObject и s3:DeleteObject. Для бакета с versioning также нужны операции чтения и удаления конкретной версии. Публичный доступ к бакету не требуется.

upload загружает индивидуальный пакет, проверяет его точные байты по TLS 1.2 с Amazon Root CA 1 и создаёт ссылку на 15 минут. cleanup удаляет объект и локальную ссылку. Ключи и ссылка сохраняются только в .local.

~~~powershell
.\okami.cmd doctor --s3
.\okami.cmd prepare
.\okami.cmd upload
~~~

Переведите робот в настройку Wi-Fi, подключите телефон к ROBOT### и выполните:

~~~powershell
.\okami.cmd bootstrap
~~~

После installed: true выключите и включите робот. Дождитесь домашнего Wi-Fi:

~~~powershell
.\okami.cmd verify
.\okami.cmd cleanup
.\okami.cmd shell
~~~

Проверка цепочки сертификата в upload выполняется на ПК; загрузчик script_url робота использует необязательную проверку. [Подробности](LOCAL_HTTPS.md#почему-нужен-https).

После установки для shell/run/info не нужны действующий AWS-профиль, доступ к бакету или интернет. После cleanup поля AWS и home_password можно удалить из локальной конфигурации; для прямого SSH достаточно robot_host и сохранённых ключей.

Документация AWS: [вход через aws login](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sign-in.html), [экспорт временных credentials для SDK](https://docs.aws.amazon.com/cli/latest/reference/configure/export-credentials.html).
