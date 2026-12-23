# Deployment model — модель розгортання

[← До вступу та змісту](../FileFlow_SRS.md)

Для локального запуску FileFlow використовує Docker Compose. Для першого корпоративного профілю обрано AWS Lightsail в Ірландії. Діаграми показують поточний локальний стек, вибрані ресурси AWS та наступний крок до HA.

## 1. Локальне розгортання

```mermaid
flowchart LR
    B["Браузер на хості / SPA"]
    subgraph HOST["Linux host або VM"]
        subgraph NET["Приватна мережа Docker Compose"]
            P["nginx reverse proxy"]
            API["FastAPI + SPA"]
            W["Python worker"]
            M["Одноразова міграція"]
            DEX["Dex OIDC"]
            AV["ClamAV"]
            PG[("PostgreSQL")]
            S3[("MinIO")]
            MON["Prometheus / Alertmanager"]
            E["Blackbox / node-exporter"]
        end
        DISK[("SSD: pgdata, objects, avdata, metrics")]
        BK["systemd / backup.py"]
        ARC[("Зашифровані локальні recovery sets")]
    end
    B -->|"loopback :8080"| P
    B -->|"loopback :9000, signed GET/PUT"| S3
    B -.->|"loopback :9090 / :9093"| MON
    P -->|"/dex/, TCP 5556"| DEX
    P -->|"HTTP 8000"| API
    API -->|"OIDC HTTP"| DEX
    API <-->|"SQL 5432"| PG
    M -->|"міграції 5432"| PG
    W <-->|"jobs / results 5432"| PG
    API <-->|"S3 API 9000"| S3
    W <-->|"stream / delete 9000"| S3
    W <-->|"INSTREAM 3310"| AV
    PG --- DISK
    S3 --- DISK
    AV --- DISK
    MON --- DISK
    MON -.->|"scrape :8000/metrics"| API
    MON -.->|"scrape"| E
    E -.->|"probe /health/ready"| P
    BK -->|"pg_dump через Compose"| PG
    BK -->|"S3 API, читання об’єктів"| S3
    BK -->|"AES-GCM"| ARC
```

Основні сервіси визначено в [compose.yaml](../../compose.yaml). Додатковий локальний стек містить Prometheus, Alertmanager, Blackbox та node-exporter. SPA входить до образу API. nginx обслуговує web/API й Dex; прямі байти йдуть між браузером і MinIO через loopback. PostgreSQL, AV, Dex та API не мають власних опублікованих портів. [compose.monitoring.yaml](../../compose.monitoring.yaml) · [nginx.conf](../../infra/nginx.conf).

## 2. Цільова топологія корпоративного розгортання

Перший профіль використовує одну Linux VM в одній AZ регіону AWS Europe (Ireland), `eu-west-1`. Для сховища резервів і зовнішніх перевірок використовується окремий AWS-акаунт Operations у Europe (Frankfurt), `eu-central-1`.

```mermaid
flowchart TB
    U["Працівник / браузер"]
    DNS["Route 53: дві DNS-зони"]
    IDP["Корпоративний IdP / OIDC"]
    REG["Amazon ECR: release digests"]
    BS["Better Stack: receiver, heartbeat, чергування"]
    subgraph AWS["AWS: основний акаунт, eu-west-1"]
        subgraph AZ["Одна Availability Zone"]
            FW["Lightsail firewall і static IPv4"]
            subgraph VM["Lightsail VM: 4 vCPU, 8 GB RAM"]
                P["nginx TLS edge: app і storage virtual hosts"]
                API["API / BFF та SPA"]
                W["Worker + ClamAV / freshclam"]
                PG[("PostgreSQL")]
                OBJ[("MinIO: приватний bucket")]
                MON["Prometheus / Alertmanager"]
                BK["systemd / backup.py"]
            end
            DBV[("Lightsail SSD: pgdata, 30 GB")]
            OV[("Lightsail SSD: objects, metrics, staging, 240 GB")]
        end
    end
    subgraph OPS["AWS: окремий акаунт Operations, eu-central-1"]
        CW["CloudWatch Synthetics і SLO alarms"]
        EV["EventBridge / Lambda: закриття хвилинних слотів"]
        SNS["SNS: firing / resolved"]
        BACK[("Amazon S3: recovery sets та журнал DR")]
        SECRET["Secrets Manager: ключ і конфігурація restore"]
    end
    U --> DNS
    DNS --> FW
    U -->|"HTTPS app і signed storage GET/PUT"| FW
    FW --> P
    P -->|"app host"| API
    P -->|"окремий storage domain"| OBJ
    API <-->|"OIDC HTTPS"| IDP
    API <-->|"SQL"| PG
    API <-->|"S3 control API"| OBJ
    W <-->|"jobs / results"| PG
    W <-->|"stream / delete"| OBJ
    PG --- DBV
    OBJ --- OV
    MON --- OV
    REG -->|"pull за digest"| VM
    MON -.->|"scrape через приватну мережу"| API
    MON -->|"alerts і watchdog"| BS
    CW -->|"HTTPS probes app і storage"| FW
    CW --> EV
    EV -->|"метрика завершеного слота"| CW
    CW --> SNS
    SNS -->|"HTTPS"| BS
    BK -->|"pg_dump"| PG
    BK -->|"copy referenced objects"| OBJ
    BK -->|"зашифрований recovery set"| BACK
    SECRET -.->|"роль відновлення"| BK
```

Прямокутники позначають сервіси й процеси, циліндри — персистентні ресурси, вкладені області — зони та адміністративні межі. Обидва HTTPS hostnames ведуть на static IPv4. nginx передає підписаний Host і байти потоково. Storage розміщують на окремому реєстровому домені за вимогами T13, наприклад `app.fileflow.example` та `objects.fileflow-content.example`. Зовнішній probe, backup і маршрути сповіщень налаштовують перед допуском корпоративного трафіку. [Lightsail bundles](https://docs.aws.amazon.com/lightsail/latest/userguide/amazon-lightsail-bundles.html) · [ClamAV signature management](https://docs.clamav.net/manual/Usage/SignatureManagement.html).

## 3. Каталог ресурсів і персистентність

| Ресурс / тип | Локальний профіль | Цільова роль і наслідок відмови |
|---|---|---|
| Linux VM / compute | Один хост із Docker Engine | Lightsail Compute-optimized Xlarge-8GB Linux з public IPv4: 4 vCPU, 8 GB RAM, системний SSD 320 GB, static IPv4. Втрата VM зупиняє контейнери. |
| SSD / block storage | Named volumes `pgdata`, `objects`, `avdata`; опційно `metrics` | Зашифровані Lightsail attached SSD 30 GB для PostgreSQL і 240 GB для MinIO, метрик і staging. Окремий том PostgreSQL із власними A06 порогами. |
| Reverse proxy / ingress | nginx, host loopback 8080 | DNS і TLS 1.2+ для app/storage. Виявлення відмови зовнішнім HTTPS probe. |
| API, worker, migrate / compute | Спільний image, різні процеси. Міграція чекає PostgreSQL; API й worker чекають її завершення | API обслуговує SSO/ACL/метадані; worker виконує SCAN/COMPLETE/CLEANUP/PURGE. Jobs переживають restart. |
| PostgreSQL / database | Том `pgdata`, окрема міграційна роль, API/worker з прикладною роллю | Єдиний primary; відмова блокує транзакції. Ціль — розділені service roles. |
| MinIO / object storage | Том `objects`, приватний bucket, loopback 9000 | Приватні об’єкти та signed GET/PUT. Цільові credentials обмежені обов’язками сервісів. |
| ClamAV / scanner | Том `avdata` для сигнатур, TCP 3310 лише всередині Compose | Недоступність залишає новий вміст у карантині. Ціль — scanner network з обмеженим egress. |
| Dex / identity | Тестові користувачі, `.local/dex.yaml` і `.local/dex-data` | Корпоративний OIDC замінює Dex. Перевірка свіжості ідентичності керує допуском під час відмови. |
| Monitoring / management | Опційні Prometheus, Alertmanager, node-exporter і Blackbox; TSDB у `metrics` | CloudWatch Synthetics у Frankfurt, Application Signals для SLO, SNS і Better Stack для інцидентів. Better Stack окремо приймає Alertmanager та heartbeat. |
| Backup / recovery | systemd timer і `scripts/backup.py`; зашифровані архіви в `backups/` | Amazon S3 Standard з Block Public Access, versioning і lifecycle в акаунті Operations. AWS Secrets Manager окремо від bucket для копії ключа й конфігурації recovery. |
| Git і registry / supply chain | Локальна збірка програмного образу; сторонні образи pinned у Compose | Amazon ECR з immutable tags і deploy за digest. У разі відмови відкладається новий deploy. |

## 4. Ресурсний бюджет

| Контейнер | Ліміт RAM у Compose |
|---|---:|
| API, worker, migrate | 384 MiB кожен; migrate завершується перед запуском API/worker |
| PostgreSQL | 384 MiB |
| MinIO | 512 MiB |
| ClamAV | 2 304 MiB |
| Dex / nginx | 128 / 64 MiB |
| Prometheus / Alertmanager / node-exporter / Blackbox | 256 / 64 / 64 / 48 MiB |

Compose обмежує API до 3 vCPU, а worker до 1 vCPU. Ліміти сталих контейнерів разом із моніторингом становлять 4 592 MiB. Решта бюджету 8 GiB потрібна OS, Docker, кешу диска і збіркам. Системний SSD використовується для ОС, образів і відтворюваних кешів. На томі 30 GB розміщуються PostgreSQL і WAL. На томі 240 GB передбачено 60 GB для живих об’єктів, 10 GB для метрик і логів, 130 GB для тимчасових даних backup і 40 GB резерву. Перед допуском перевіряють фактичний максимум проміжних файлів backup на цільовому обсязі. Після перевірки зовнішньої копії локальний staging очищають. [Lightsail block storage](https://docs.aws.amazon.com/lightsail/latest/userguide/amazon-lightsail-faq-block-storage.html).

Локально перевірено ліміт 20 сесій upload і граничний розмір файла. У короткому тесті 50 окремих користувачів одночасно виконали 25 запитів перегляду та 25 запитів пошуку. Усі запити успішні, p95 становив **225,87 мс** за цілі ≤700 мс. Час входу до виміру не входив. Тривале навантаження та роботу з 200 обліковими записами ще потрібно перевірити. [Вимірювання](../VERIFICATION.md#verification-on-2026-12-12).

### Орієнтовна місячна вартість

Розрахунок для 30 днів, без податків. Припущення включають 60 повних архівів із середнім розміром 50 GB, одну щохвилинну canary з окремими кроками API/storage і двох платних чергових. Ціни звіряють у вибраних регіонах перед створенням ресурсів.

| Ресурс | Припущення | USD/міс. |
|---|---|---:|
| Lightsail VM | Compute-optimized Xlarge-8GB Linux, public IPv4 | 84,00 |
| Lightsail SSD | (30 + 240) GB × $0,10/GB | 27,00 |
| Amazon S3 Standard, Frankfurt | 60 × 50 GB × орієнтовно $0,025/GB за місяць | 75,00 |
| CloudWatch Synthetics | 43 200 запусків × орієнтовно $0,0012 | 51,84 |
| Better Stack | Два responders × $34 при помісячній оплаті | 68,00 |
| Інші сервіси | Плановий резерв для DNS-зон, ECR, Secrets Manager, CloudWatch alarms/SLI, SNS і звичайних S3 запитів | 10,00 |
| **Разом для планування** | **Близько $316/міс.** | **315,84** |

Окремо оцінюють домени, корпоративний IdP, можливі витрати на міжрегіональну передачу, великий restore та версії об’єктів поза розрахованим обсягом. Місячну витрату S3 перераховують за фактичним середнім розміром набору. [AWS Lightsail Pricing](https://aws.amazon.com/lightsail/pricing/) · [S3 Pricing](https://aws.amazon.com/s3/pricing/) · [CloudWatch Pricing](https://aws.amazon.com/cloudwatch/pricing/) · [Better Stack Pricing](https://betterstack.com/pricing).

## 5. Мережа, порти та секрети корпоративного середовища

| Звідки → куди | Доступ | Правило |
|---|---|---|
| Internet → proxy | TCP 443, за потреби 80 для redirect/ACME | Тільки app/storage hostnames; TLS 1.2+, CORS storage лише для SPA origin. |
| Developer → SSH | TCP 22 | Ключ, allowlist або VPN. Адмінські dashboards — через SSH tunnel/VPN. |
| Proxy → API / S3 | Приватні порти контейнерів | Host headers і canonical URL зберігаються для перевірки підпису S3; час синхронізований. |
| API/worker → PostgreSQL | TCP 5432 у data network | Немає public port mapping; окремі DB-ролі й connection pools. |
| Worker → AV | Приватний scanner port | Не публікується на host; AV не має DB чи S3 admin credentials. |
| API → IdP, VM → registry/update endpoints | Вихідний HTTPS | Список потрібних залежностей, без довільного fetch URL від користувача. |
| Monitoring → metrics/exporters | Приватні management ports | `/metrics` не маршрутизується у public proxy. Grafana/Prometheus не доступні анонімно. |
| Backup → зовнішнє storage | Вихідний HTTPS | Окремий ключ із мінімальними правами, окремі credentials для restore і видалення backup. |

API підписує публічний HTTPS storage hostname і конкретні method/key/part. Storage edge приймає CORS лише від точного origin SPA та примусово встановлює заголовки для GET за T13. Bucket приватний, адміністративна консоль доступна через мережу управління. Signed PUT і GET перевіряють з іншої машини. [Модель загроз](./09-security-model.md#4-реєстр-загроз-і-mitigation-plan).

Локальний `scripts/setup.py` створює приватну конфігурацію поза Git. Для корпоративного розгортання заплановано менеджер секретів та окремі права для API, фонового обробника й процесу відновлення. TLS і signed S3-запит перевіряють із браузера за публічним storage hostname. [Локальна процедура](../LOCAL_DEVELOPMENT.md).

## 6. Шлях від коду до release

1. У feature branch виконати unit/integration тести, API contract check, перевірку залежностей і secret scan.
2. Зібрати API/worker із одного commit, SPA — з того самого release; опублікувати образи за digest. Не використовувати mutable `latest` як ідентифікатор релізу.
3. Записати release manifest: Git SHA, digests, версія schema, конфігурація без секретів, посилання на успішний recovery set.
4. Перед міграцією перевірити свіжість backup та вільний диск. Виконати backward-compatible міграцію окремим одноразовим контейнером, а не конкурентно у кожному API/worker.
5. Оновити сервіси, дочекатися DB health, schema readiness і API readiness. `depends_on` із health condition допомагає під час запуску, але застосунок усе одно має переживати подальші розриви залежностей. [Docker Compose startup order](https://docs.docker.com/compose/how-tos/startup-order/).
6. Виконати smoke flow: SSO → upload невеликого тестового файла → CLEAN → download checksum → share потрібному адресату → revoke → новий resolve denied.
7. За регресії повернути попередні image digests. Schema rollback допускається лише якщо міграція оборотна й перевірена; інакше forward fix або контрольований restore. Повернення старого image не скасовує автоматично міграцію БД.

У dev-VM припустиме коротке maintenance window. Тут не обіцяється zero-downtime deployment. Перевірки NFR та RMA виконуються після змін, які впливають на відповідні гарантії.

## 7. Backup і відновлення

Скрипт локального backup зупиняє API й worker на час узгодженого знімка, створює PostgreSQL dump та AES-GCM архів усіх об’єктів із checksum manifest. Після окремого встановлення таймер systemd запускає скрипт кожні 12 год. Строк зберігання архівів становить 30 діб. Успішне створення й перевірка оновлюють показник віку точки відновлення. [Backup script](../../scripts/backup.py) · [Backup timer](../../scripts/install-backup-timer.py).

У корпоративному профілі окрема роль записує зашифрований архів у bucket `fileflow-recovery` з versioning та 30-денним lifecycle в акаунті Operations. Роль завантаження має право запису лише в потрібний prefix, роль перевірки й відновлення має доступ на читання і ключ із Secrets Manager. Права видалення та зміни retention є окремими. Скрипт або wrapper публікує checksum, `snapshotAt` і маркер завершення після перевірки завантаженого об’єкта. A08 оцінює вік підтвердженої зовнішньої точки відновлення. Окремий append-only export audit із подіями revoke/purge зберігається в Operations.

Щомісяця Operations завантажує набір в ізольоване середовище й виконує перевірку AES-GCM, checksum, DB references та анулювання сесій. Перед відкриттям доступу Security Admin звіряє події purge/revoke між snapshot та аварією й контролює застосування підтверджених змін. Вимірювані цілі від початку відмови становлять RPO ≤24 год і RTO ≤8 год. [Процедура DR](./08-resiliency-model.md#5-disaster-recovery-і-межі-slo).

## 8. Перевірка розгортання

1. Перевірити дозволені зовнішні порти, правильний TLS і доступність signed PUT/GET з іншого хоста.
2. Виконати smoke flow із §6 та звірити приватність MinIO, PostgreSQL і `/metrics`.
3. Перевірити відновлення після перезапуску API/worker зі збереженням томів і після втрати VM з off-host recovery set.
4. Зафіксувати build SHA, середовище та спостереження. Локальний прогін і межі перевірених NFR наведено в [звіті](../VERIFICATION.md).

## 9. Перехід до HA

Після перевірки DR і вимірювання трафіку розгорнути AWS VPC у двох AZ. Application Load Balancer перевіряє readiness API. ECS/Fargate підтримує мінімум дві API tasks і дві worker tasks із розміщенням у різних AZ. Спільні сесії та черга залишаються в PostgreSQL. Workers використовують наявні lease і fencing, а connection budgets враховують кількість реплік.

```mermaid
flowchart LR
    B["Браузер"]
    A["ALB / ACM TLS"]
    subgraph VPC["AWS VPC eu-west-1"]
        subgraph ZA["AZ A"]
            X["API task<br/>Worker task із ClamAV і freshclam"]
            P[("RDS PostgreSQL primary")]
        end
        subgraph ZB["AZ B"]
            Y["API task<br/>Worker task із ClamAV і freshclam"]
            S[("RDS PostgreSQL synchronous standby")]
        end
    end
    F[("Регіональний Amazon S3 Standard: live objects")]
    C["CloudFront: signed GET, OAC, заголовки T13"]
    O["Off-host backup і probes"]
    B -->|"HTTPS app"| A
    A -->|"readiness"| X
    A -->|"readiness"| Y
    X -->|"RDS writer endpoint"| P
    Y -->|"RDS writer endpoint"| P
    P -->|"Multi-AZ synchronous replication"| S
    X <-->|"S3 service role"| F
    Y <-->|"S3 service role"| F
    B -->|"signed multipart PUT"| F
    B <-->|"signed GET ≤60 с, окремий домен"| C
    C -->|"origin access control"| F
    P -.-> O
    F -.-> O
```

У кожній зоні заплановано окремий контейнер ClamAV поруч із worker у тій самій ECS task. Freshclam оновлюватиме сигнатури, а [A12](./12-monitoring-alerting-model.md#3-пороги-критичність-і-дії) контролюватиме вік бази, яку завантажив кожен clamd. Якщо сканер недоступний, вік бази невідомий або становить ≥48 год, worker не присвоює CLEAN. Під час тесту втрати зони перевірити, що worker в іншій зоні після завершення lease повторно бере задачу і публікує результат лише після успішного сканування.

**Порядок міграції.** Спершу перевірити IAM, sandboxed download і CORS у test bucket, потім перенести PostgreSQL у RDS Multi-AZ та об’єкти в S3 з перевіркою контрольних сум і відповідності object keys. Перед перемиканням призупинити записи й видачу нових PUT/GET, довести до кінця або скасувати відкриті multipart-сесії та звірити фінальну дельту. Після перемикання перевірити автоматичний failover RDS, повторний claim під час втрати worker, втрату AZ і NFR-02/NFR-10. Браузер передає частини через signed PUT до S3. Для скачування API видає CloudFront signed GET зі строком ≤60 с після чинної перевірки ACL/CLEAN. CloudFront з OAC читає приватні об’єкти й видає їх з окремого домену з вимкненим кешуванням та заголовками T13. Для браузера немає прямого дозволу читати S3. Перед promotion перевірити disposition, MIME, CSP, CORS і строк дії GET. Окремий резервний акаунт і probes залишаються частиною DR. [RDS Multi-AZ instance deployments](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Concepts.MultiAZSingleStandby.html) · [CloudFront signed URLs](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-signed-urls.html) · [Gliffy, приклад інфраструктурної діаграми](https://www.gliffy.com/blog/aws-architecture-diagram-examples).
