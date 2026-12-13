# Monitoring & alerting model — моніторинг і сповіщення

[← До вступу та змісту](../FileFlow_SRS.md)

Для моніторингу FileFlow визначено **15 операційних метрик** і **10 правил сповіщення**. Таблиці описують джерела даних, допустимі межі, критичність і дії відповідальних команд. Конфігурація зберігається в `infra/monitoring`. [Правила Prometheus](../../infra/monitoring/alerts.yml).

## 1. Збір метрик

```mermaid
flowchart LR
    W["Worker: scans і leases"]
    DB[("PostgreSQL: jobs, scans, DB stats")]
    API["API: middleware і /metrics"]
    N["node-exporter + textfile collector"]
    BK["Скрипт перевірки backup"]
    E["Blackbox exporter"]
    RP["nginx /health/ready"]
    P["Prometheus"]
    A["Alertmanager: local dashboard"]
    X["Цільовий off-host monitor"]
    W --> DB
    DB --> API
    BK --> N
    P -->|"scrape 15 с"| API
    P -->|"scrape 15 с"| N
    P -->|"probe 15 с"| E
    E --> RP
    P -->|"alert rules: 30 с"| A
    X -.->|"цільовий зовнішній HTTPS probe"| RP
    A -.->|"цільовий heartbeat / notifications"| X
```

Prometheus скрейпить `api:8000`, `node-exporter:9100`, власний endpoint та edge probe через Blackbox. Edge probe звертається до nginx, а readiness перевіряє PostgreSQL і bucket. Фонові scan/FAILED зберігаються в PostgreSQL і віддаються API під час scrape. Для backup скрипт записує timestamp підтвердженого snapshot у textfile collector. Локальна TSDB має retention 30 днів і ліміт 1 GB. `/metrics` заблоковано на nginx; Prometheus і Alertmanager прив’язані до loopback. [Конфігурація scrape](../../infra/monitoring/prometheus.yml) · [Compose](../../compose.monitoring.yaml).

## 2. Каталог операційних метрик

| ID / метрика | Тип, формула й одиниця | Виміри | Ресурс / джерело | Зв’язок |
|---|---|---|---|---|
| O01 Доступність API | Gauge `probe_success`, 0/1. Місячна доступність = 100 × успішні / заплановані probes | `job=edge`, `instance` | Blackbox → nginx → API, PostgreSQL, MinIO | NFR-01, A01 |
| O02 p95 browse/search | Histogram `fileflow_http_request_duration_seconds_bucket`, p95 секунд за 5 хв | `route`, `method`, `route_group`, `le` | API middleware, група `browse_search` | NFR-02, A02 |
| O03 Частка HTTP 5xx | Похідний gauge, 100 × rate 5xx / rate усіх за 5 хв | `route`, `method`, `status_class` джерела | API `fileflow_http_requests_total`; edge failures видно через O01 | NFR-01, A02 |
| O04 Частка помилок залежності | Похідний gauge, 100 × failure rate / total rate за 5 хв | `dependency`, `operation`, `result` | `fileflow_dependency_requests_total`, адаптери OIDC/storage API та підсумки scan для AV; browser PUT окремо | R01, R06, R11, A03 |
| O05 Вік найстарішої задачі | Gauge `fileflow_jobs_oldest_unfinished_age_seconds` для QUEUED/RUNNING; 0 за порожньої черги | `job_kind` | PostgreSQL через API scrape | R07, R10, A04 |
| O06 Нові FAILED jobs | Counter `fileflow_jobs_failed_total`, приріст за 15 хв | `job_kind`, `reason_code` | PostgreSQL, тригер зміни стану | R10–R15, A04 |
| O07 p95 scan | Histogram `fileflow_scan_duration_seconds_bucket`; p95 секунд за 15 хв | `outcome`, `size_bucket`, `le` | Worker → PostgreSQL → API scrape | FR-06, R11 |
| O08 CPU busy | Похідний gauge, 100 × (1 − середня idle rate за 5 хв) | `instance`, `cpu`, `mode` джерела | VM, node-exporter `node_cpu_seconds_total` | NFR-02/03, A05 |
| O09 Зайнята RAM | Похідний gauge, 100 × (1 − MemAvailable / MemTotal) | `instance` | VM, node-exporter `node_memory_*` | Бюджет VM, A05 |
| O10 Disk/inode utilization | Похідний gauge, 100 × (1 − доступні байти або вільні inodes / відповідна місткість) | `device`, `mountpoint`, `fstype` | VM, node-exporter `node_filesystem_*` | PostgreSQL, MinIO, R06, A06 |
| O11 Використання підключень БД | Похідний gauge, 100 × connections / connection budget | `instance` scrape | PostgreSQL `pg_stat_activity`; API видає `fileflow_db_connections` і бюджет | NFR-02, A07 |
| O12 Найдовший активний запит, що очікує lock | Gauge `fileflow_db_lock_wait_seconds`, секунди від query start | `instance` scrape | PostgreSQL `pg_stat_activity` через API; вік запиту слугує оцінкою | R08, R13, A07 |
| O13 Вік recovery point | Gauge timestamp `fileflow_last_verified_recovery_point_timestamp_seconds`; години = (now − timestamp) / 3600 | `instance` scrape | Перевірений архів → textfile collector; час snapshot | NFR-06, A08 |
| O14 Строк TLS | Gauge `probe_ssl_earliest_cert_expiry`; дні = (expiry − now) / 86 400 | `job`, `instance` | Blackbox для HTTPS. Для локального HTTP ряду немає | NFR-04, A09 |
| O15 Стан scrape | Gauge `up`, 0/1 для налаштованого target | `job`, `instance` | Prometheus: API, host exporter, edge probe, власні метрики | Телеметрія, A10 |

Для counters використовують `rate/increase` з поправкою на restart; для p95 підсумовують bucket rates перед `histogram_quantile`. За відсутності ряду dashboard показує **No data**. ID користувача, файла, запиту та URL з параметрами до labels не потрапляють. RMA використовує захищені логи й request/job ID для розслідування окремих збоїв. [Інструментування](../../app/observability.py).

## 3. Пороги, критичність і дії

Значення на межі дозволені, якщо умова використовує **>** або **<**. `for` вказує, скільки має триматися умова в Prometheus перед firing.

| Alert / сигнали | Допустимі значення | Умова і `for` | Тип / severity | Mitigation / власник |
|---|---|---|---|---|
| A01 API unavailable / O01 | 1 | Probe = 0 або весь edge series відсутній, **2 хв** | Доступність / Critical | Operations перевіряє nginx, API, PostgreSQL і MinIO. Для відмови процесу — контрольований restart/rollback, для втрати VM — recovery procedure. Після цього перевіряє SSO, browse і download. |
| A02 Metadata slow or failing / O02/O03 | p95 0–0,7 с; 5xx 0–1% | p95 >0,7 с або 5xx >1% за 5 хв, ≥100 API-запитів за ці 5 хв; **10 хв** | Затримка/частка / Warning | Backend звіряє маршрут, DB waits і release; знижує конкуренцію jobs або відкочує регресивний реліз. |
| A03 Dependency failures / O04 | 0–<5% за 5 хв | ≥5% помилок однієї залежності за 5 хв; **5 хв** | Частка / Warning | Operations перевіряє IdP, storage або ClamAV; worker тримає неперевірений файл у карантині. |
| A04 Worker stalled / O05/O06 | Job age 0–900 с; нові FAILED = 0 | Вік >900 с або приріст FAILED >0 за 15 хв; **5 хв** | Вік/приріст / Critical | Worker owner перевіряє job kind, lease і залежність. Після усунення причини security admin запускає Retry та перевіряє кінцевий стан і відсутність дубльованого ефекту. |
| A05 Resource pressure / O08/O09 | CPU 0–80%; RAM 0–85% | CPU >80% за 5 хв або RAM >85%; **10 хв** | Насичення / Warning | Operations зупиняє зайві збірки й перевіряє OOM; за стійкого навантаження коригує VM. |
| A06 Disk pressure / O10 | Байти та inodes 0–80% | Використання байтів або inodes >80% на доступній для запису файловій системі без `tmpfs`, `overlay` і `squashfs`; **10 хв** | Насичення / Warning | Operations перевіряє файлову систему й обсяг multipart. За погіршення призупиняє нові uploads, звільняє місце штатною ротацією або підтвердженим cleanup, розширює диск. |
| A07 Database pressure / O11/O12 | Connections 0–80%; оцінка lock wait 0–1 с | Connections >80% або lock wait >1 с; **5 хв** | Насичення/блокування / Warning | Backend переглядає активні транзакції, пул і джерело blocker. Зберігає CAS/ACL/hold інваріанти. |
| A08 Backup stale / O13 | 0–24 год і наявний timestamp | Вік >24 год або timestamp відсутній; **5 хв** | Свіжість / Critical | Operations відновлює timer, місце чи ключі, створює й перевіряє новий архів та проводить ізольований restore. Звіряє manifest, байти й RPO. |
| A09 TLS expiring / O14 | ≥14 днів | <14 днів; **1 год** | Строк сертифіката / Warning | Operations поновлює сертифікат і перевіряє TLS app/storage після зміни. Потрібен HTTPS target. |
| A10 Scrape missing / O15 | 1 для кожного очікуваного target | `up=0`; **2 хв** | Доступність телеметрії / Critical | Operations перевіряє target, exporter, мережу й конфігурацію scrape; звіряє появу свіжих рядів. Для виявлення втрати всього вузла потрібно підключити зовнішній монітор. |

Окремо від A01 SRS вимагає ≥99,5% за календарний місяць за незалежним плановим probe. Для A08 точка відновлення має перебувати в межах RPO, тому локальний таймер налаштовано на 12 год. A03 без мінімального обсягу викликів чутливий до малого трафіку. A10 бачить відмову налаштованого target; вилучення target із конфігурації потребує окремого контролю списку очікуваних цілей.

## 4. Доставка та перевірка

Локальний Alertmanager групує за `alertname`, чекає 30 с до першої групи, використовує інтервал групи 5 хв і повтор 4 год. Receiver `local-dashboard` показує стан на `localhost:9093`. Перед корпоративним розгортанням команда експлуатації під’єднує окремий receiver та зовнішні HTTPS probes до app/storage, а також heartbeat із незалежним сповіщенням про втрату monitoring. [Alertmanager config](../../infra/monitoring/alertmanager.yml).

| Перевірка | Очікуваний сигнал |
|---|---|
| Зупинити API та перевірити edge probe | A01 після 2 хв; O01 і O15 розрізняють результат probe і scrape. |
| Перевірити 5xx/p95 із достатнім API-трафіком | A02 враховує ≥100 відповідей і `for: 10m`. |
| Відтворити недоступний scanner у тесті | A03/A04 за умови досягнення порогів; upload залишається PROCESSING/PENDING_SCAN. |
| Подати тестові значення RAM, диска, backup age і TLS | A05/A06/A08/A09 спрацьовують на відповідному боці межі. |
| Зупинити exporter; окремо вимкнути VM у тестовому середовищі | Локально A10 для exporter; незалежний probe потрібен для перевірки втрати всієї VM. |
| Створити й перевірити архів, потім виконати ізольоване відновлення | `backup.py create` після перевірки архіву записує час знімка `snapshotAt` для O13. `backup.py drill` перевіряє контрольні суми й посилання БД та залишає час точки відновлення без змін. |

Перевірка 12.12.2026 зафіксувала чотири доступні scrape targets, проходження `promtool check rules` для десяти правил і реальний backup/restore drill. Перевірку маршрутизації до зовнішнього receiver виконують після його налаштування. [Звіт](../VERIFICATION.md#verification-on-2026-12-12) · [RMA workbook](./08-resiliency-model.md#3-rma-workbook).
