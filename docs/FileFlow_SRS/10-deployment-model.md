# Deployment model — модель розгортання

[← До вступу та змісту](../FileFlow_SRS.md)

Для локального запуску FileFlow використовує Docker Compose. Цільова архітектура корпоративного розгортання передбачає одну віртуальну машину Linux. Діаграми показують розміщення сервісів, мережеві межі, постійні томи та зовнішні залежності.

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

```mermaid
flowchart TB
    U["Працівник: браузер"]
    DEV["Розробник: VS Code / SSH"]
    DNS["DNS: app і storage hostnames"]
    IDP["Зовнішній корпоративний IdP / OIDC"]
    REG["Git repository + container registry"]
    EXT["Незалежний HTTPS probe / notification receiver"]
    BACK[("Зовнішнє зашифроване backup storage")]
    subgraph CLOUD["Один регіон / одна зона провайдера"]
        FW["Cloud firewall: 443 public, 22 restricted"]
        subgraph VM["Linux VM: 4 vCPU, 8 GiB RAM, 160 GB SSD"]
            SSH["Приватний доступ до Linux host"]
            P["Reverse proxy: TLS, SPA, app/storage routing"]
            subgraph APP["Compose app network"]
                API["API / BFF container"]
                W["Worker container: scan, purge, cleanup"]
                AV["AV container: no public listener"]
            end
            subgraph DATA["Compose private data network"]
                PG[("PostgreSQL container")]
                S3[("S3-compatible container")]
            end
            subgraph OPS["Compose management network"]
                MON["Prometheus + Alertmanager + опційний Grafana"]
                NODE["Host exporter"]
                BK["Scheduled backup process"]
            end
            DISK[("Persistent SSD volumes: DB, objects, metrics")]
        end
    end
    U -->|"DNS lookup"| DNS
    U -->|"HTTPS 443"| FW
    DEV -->|"SSH 22: key + allowlist or VPN"| FW
    FW --> P
    FW -->|"SSH"| SSH
    P -->|"app host /api"| API
    P -->|"storage host signed GET/PUT"| S3
    API <-->|"SQL"| PG
    W <-->|"jobs / results"| PG
    W <-->|"stream / delete"| S3
    W <-->|"scan"| AV
    API <-->|"storage control API"| S3
    API <-->|"OIDC HTTPS"| IDP
    U <-->|"SSO redirect"| IDP
    REG -->|"pull immutable images"| VM
    PG --- DISK
    S3 --- DISK
    MON --- DISK
    MON -.->|"API metrics і агрегати DB"| API
    MON -.->|"CPU, RAM, disk та backup age"| NODE
    EXT -->|"HTTPS probe"| FW
    MON -->|"alert notifications / heartbeat"| EXT
    BK -->|"snapshot + manifest"| PG
    BK -->|"copy referenced objects"| S3
    BK -->|"encrypted recovery set"| BACK
```

Прямокутники показують процеси й вузли, циліндри — персистентні дані, вкладені області — мережеві та адміністративні межі. Суцільні лінії показують робочий трафік, пунктирні — спостережуваність. TLS edge маршрутизує `app` та `storage` за hostname, зберігає підписаний Host і передає S3-трафік потоково. Цільові мережі, корпоративний IdP, off-host backup і зовнішні сповіщення потребують налаштування середовища.

## 3. Каталог ресурсів і персистентність

| Ресурс / тип | Локальний профіль | Цільова роль і наслідок відмови |
|---|---|---|
| Linux VM / compute | Один хост із Docker Engine | 4 vCPU / 8 GiB як старт. Втрата хоста зупиняє локальні контейнери. |
| SSD / block storage | Named volumes `pgdata`, `objects`, `avdata`; опційно `metrics` | Орієнтир 160 GB; зашифрований persistent disk. Off-host копія потрібна при втраті диска. |
| Reverse proxy / ingress | nginx, host loopback 8080 | DNS і TLS 1.2+ для app/storage. Виявлення відмови зовнішнім HTTPS probe. |
| API, worker, migrate / compute | Спільний image, різні процеси. Міграція чекає PostgreSQL; API й worker чекають її завершення | API обслуговує SSO/ACL/метадані; worker виконує SCAN/COMPLETE/CLEANUP/PURGE. Jobs переживають restart. |
| PostgreSQL / database | Том `pgdata`, окрема міграційна роль, API/worker з прикладною роллю | Єдиний primary; відмова блокує транзакції. Ціль — розділені service roles. |
| MinIO / object storage | Том `objects`, приватний bucket, loopback 9000 | Приватні об’єкти та signed GET/PUT. Цільові credentials обмежені обов’язками сервісів. |
| ClamAV / scanner | Том `avdata` для сигнатур, TCP 3310 лише всередині Compose | Недоступність залишає новий вміст у карантині. Ціль — scanner network з обмеженим egress. |
| Dex / identity | Тестові користувачі, `.local/dex.yaml` і `.local/dex-data` | Корпоративний OIDC замінює Dex. Перевірка свіжості ідентичності керує допуском під час відмови. |
| Monitoring / management | Опційні Prometheus, Alertmanager, node-exporter і Blackbox; TSDB у `metrics` | Зовнішній probe і receiver бачать втрату хоста. За потреби можна підключити Grafana. |
| Backup / recovery | systemd timer і `scripts/backup.py`; зашифровані архіви в `backups/` | Off-host storage та окремо захищені ключі. Перевірка віку і restore. |
| Git і registry / supply chain | Локальна збірка програмного образу; сторонні образи pinned у Compose | Registry із незмінними release digests; у разі відмови відкладається новий deploy. |

## 4. Ресурсний бюджет

| Контейнер | Ліміт RAM у Compose |
|---|---:|
| API, worker, migrate | 384 MiB кожен; migrate завершується перед запуском API/worker |
| PostgreSQL | 384 MiB |
| MinIO | 512 MiB |
| ClamAV | 2 304 MiB |
| Dex / nginx | 128 / 64 MiB |
| Prometheus / Alertmanager / node-exporter / Blackbox | 256 / 64 / 64 / 48 MiB |

Compose обмежує API до 3 vCPU, а worker до 1 vCPU. Ліміти сталих контейнерів разом із моніторингом становлять 4 592 MiB. Решта бюджету 8 GiB потрібна OS, Docker, кешу диска і збіркам. У цільовій конфігурації на SSD місткістю 160 GB передбачено 20 GB OS, 20 GB образи, 15 GB PostgreSQL, 60 GB об’єкти, 10 GB метрики й логи, 10 GB staging і 25 GB резерв. Локальним архівам потрібна окрема ємність відповідно до обсягу даних і кількості копій.

Локально перевірено ліміт 20 сесій upload і граничний розмір файла. У короткому тесті 50 окремих користувачів одночасно виконали 25 запитів перегляду та 25 запитів пошуку. Усі запити успішні, p95 становив **225,87 мс** за цілі ≤700 мс. Час входу до виміру не входив. Тривале навантаження та роботу з 200 обліковими записами ще потрібно перевірити. [Вимірювання](../VERIFICATION.md#verification-on-2026-12-12).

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

TLS URL storage має бути доступним браузеру: внутрішній hostname контейнера у signed URL не працює. Перевірка на іншому комп'ютері обов'язкова. API підписує конкретні method/key/part, bucket лишається приватним, адміністративна консоль storage не публікується.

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

Для хостової аварії recovery sets, `.env` і конфігурацію IdP зберігають у захищених місцях поза VM, ключ архіву — окремо. Ізольований restore перевіряє всі об’єкти, checksum, DB references та анулювання сесій. Перед promotion звіряють події purge/revoke після snapshot. Цілі — RPO ≤24 год і RTO ≤8 год. [Процедура відновлення](./08-resiliency-model.md#5-disaster-recovery-і-межі-slo).

## 8. Перевірка розгортання

1. Перевірити дозволені зовнішні порти, правильний TLS і доступність signed PUT/GET з іншого хоста.
2. Виконати smoke flow із §6 та звірити приватність MinIO, PostgreSQL і `/metrics`.
3. Перевірити відновлення після перезапуску API/worker зі збереженням томів і після втрати VM з off-host recovery set.
4. Зафіксувати build SHA, середовище та спостереження. Локальний прогін і межі перевірених NFR наведено в [звіті](../VERIFICATION.md).

Оформлення мережевих меж, типів ресурсів і зовнішніх залежностей спирається на [приклади інфраструктурних діаграм Gliffy](https://www.gliffy.com/blog/aws-architecture-diagram-examples).
