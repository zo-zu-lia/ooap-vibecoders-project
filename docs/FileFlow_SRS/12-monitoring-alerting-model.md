# Monitoring & alerting model — моніторинг і сповіщення

[← До вступу та змісту](../FileFlow_SRS.md)

Модель охоплює **19 операційних метрик і 14 типів сповіщень**. На локальному HTTP-стенді метрика O14 і сповіщення A09 потребують окремої HTTPS-цілі. Метрика O13 з’являється після першого успішного резервування. До цього A08 виявляє відсутність копії. У [конфігурації Prometheus](../../infra/monitoring/alerts.yml) є 16 умов сповіщення, бо A11 та A12 мають окремі рівні Warning і Critical. Ще одне правило обчислює хвилинний показник доступності. За замовчуванням [Alertmanager](../../infra/monitoring/alertmanager.yml) показує інциденти локально. [Webhook](../LOCAL_DEVELOPMENT.md#optional-alert-webhook) вмикається окремо.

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
    X["CloudWatch Synthetics / SLO alarms"]
    BS["Better Stack: черговий, Slack, телефон"]
    W --> DB
    DB --> API
    BK --> N
    P -->|"scrape 15 с"| API
    P -->|"scrape 15 с"| N
    P -->|"probe 15 с"| E
    E --> RP
    P -->|"alert rules: 30 с"| A
    X -.->|"зовнішній HTTPS probe: app і storage"| RP
    A -.->|"webhook і watchdog"| BS
    X -.->|"SNS → HTTPS"| BS
```

Prometheus скрейпить `api:8000`, `node-exporter:9100`, власний endpoint та edge probe через Blackbox. Edge probe звертається до nginx, а readiness перевіряє PostgreSQL і bucket. Фонові scan/FAILED зберігаються в PostgreSQL і віддаються API під час scrape. Для backup скрипт записує timestamp підтвердженого snapshot у textfile collector. Локальна TSDB має retention 30 днів і ліміт 1 GB. `/metrics` заблоковано на nginx; Prometheus і Alertmanager прив’язані до loopback. [Конфігурація scrape](../../infra/monitoring/prometheus.yml) · [Compose](../../compose.monitoring.yaml).

## 2. Каталог операційних метрик

| ID / метрика | Тип, формула й одиниця | Виміри | Ресурс / джерело | Зв’язок |
|---|---|---|---|---|
| O01 Доступність API | Gauge `probe_success`, 0/1. Місячна доступність = 100 × успішні / заплановані probes | `job=edge`, `instance` | Blackbox → nginx → API, PostgreSQL, MinIO | NFR-01, A01, A11 |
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

| Додатковий локальний сигнал | Тип і джерело | Розріз / призначення |
|---|---|---|
| O16 Вік активної бази ClamAV | `time() - fileflow_clamav_db_timestamp_seconds`. API під час scrape опитує приватний VERSION не частіше разу на хвилину. `fileflow_clamav_last_success_timestamp_seconds` показує час останнього успіху. Worker перевіряє дату перед скануванням і повторно перед дозволом на CLEAN. | `instance`, A12, R22–R24 |
| O17 Втрачені події аналітики | Counter `analytics_events_dropped_total` з API, уже доступний у `/metrics`. Лічильник зростає за переповнення буфера або невдалого запису. | `instance`, A13, R32 |
| O18 Продуктовий трафік | `fileflow_product_http_requests_total` рахує спроби перегляду, пошуку, завантаження й отримання URL з автентифікованою сесією. Health, metrics і polling виключено. Демо-середовище рахує також тестові запити користувачів. `fileflow_product_traffic_expected` задає робоче вікно. | `instance`, A14 |
| O19 Свіжість агрегатів | `time() - fileflow_analytics_last_success_timestamp_seconds`; мітка повністю опублікованого refresh. Проміжний результат не змінює timestamp. | `instance`, 0 до першого успішного перерахунку, R31–R33 |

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
| A10 Scrape missing / O15 | 1 для кожного очікуваного target | `up=0` або відсутній лічильник O18; **2 хв** | Доступність телеметрії / Critical | Operations перевіряє target, exporter, мережу й конфігурацію scrape; звіряє появу свіжих рядів. Для виявлення втрати всього вузла потрібно підключити зовнішній монітор. |

Для корпоративного запуску A08 має перевіряти off-host копію, A10 — також перелік очікуваних targets і зовнішній watchdog.

| Alert / сигнали | Допустимі значення | Умова, вікно і дія |
|---|---|---|
| A11 SLO burn rate / O01 | Burn нижче порогів | Critical, якщо burn ≥14,4 одночасно за 1 год і 5 хв. Warning, якщо burn ≥6 за 6 год і 30 хв. Черговий застосовує A01 runbook і звіряє джерело втрати бюджету. |
| A12 ClamAV signatures stale / O16 | База <24 год, останнє опитування ≤5 хв | Warning за віку ≥24 год протягом 5 хв. Critical за віку ≥48 год або відсутнього/старшого за 5 хв показника останнього опитування протягом 5 хв. Worker owner відновлює freshclam і reload. Після ≥48 год або невідомого віку нові версії залишаються PENDING_SCAN до свіжого підтвердженого scan. |
| A13 Analytics observations dropped / O17 | Приріст 0 за 10 хв | Warning, якщо `sum(increase(analytics_events_dropped_total[10m])) > 0`. Backend звіряє timestamp, буфер і DB pressure та позначає уражений інтервал як неповний. |
| A14 No product traffic / O18 | Приріст >0 за 30 хв в активний період | Warning, якщо приріст 0 за 30 хв протягом 5 хв, edge probe і API scrape здорові. Доставка в робочі дні 09:30–18:00 за Europe/Kyiv. Черговий перевіряє SSO, DNS, шлях запиту й очікувані канікули/простої. Наявність ряду перевіряє A10. |

### SLI і бюджет помилок NFR-01

Локально Prometheus щохвилини записує `fileflow:api_bad_minute` за останньою пробою edge. Хвилина без результату за працюючого Prometheus вважається невдалою. A11 чекає на повну історію відповідного довгого вікна, 1 або 6 год. За недоступності хоста локальні правила теж зупиняються. Незалежна конфігурація нижче є цільовою. Планові паузи входять до [бюджету доступності](./08-resiliency-model.md#5-disaster-recovery-і-межі-slo).

У регіоні Frankfurt CloudWatch Synthetics щохвилини виконує два незалежно записані кроки з timeout 5 с для кожного. Помилка першого кроку дозволяє виконати другий. Крок API має отримати очікувану 2xx відповідь `/health/ready` через публічні DNS, TLS і nginx. Крок storage окремо перевіряє публічний DNS/TLS та очікувану відповідь приватного MinIO (403 з очікуваним кодом). Планова перевірка signed GET тестового CLEAN-об’єкта додатково звіряє реальну передачу й checksum. До NFR-01 входить крок API. [CloudWatch Synthetics](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch_Synthetics_Canaries.html) · [Метрики кроків](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch_Synthetics_Canaries_metrics.html).

За календарний місяць UTC очікується один результат API на хвилину. Після 2 хв допуску на доставку кожну порожню хвилину позначають failed і відкривають інцидент телеметрії, якщо порожні 3 послідовні слоти. Окрема Lambda за розкладом EventBridge обробляє хвилину із двохвилинною затримкою. Вона читає результат кроку API та публікує `FileFlow/SLI` `ApiSlotSuccess` зі значенням 100 або 0 і timestamp перевіреної хвилини. Повтори за однією хвилиною зводяться до одного значення. Окремий alarm зі статусом missing-as-breaching контролює три відсутні поспіль точки публікації SLI. `SLI = 100 × good slots / scheduled slots`. Бюджет помилок за цілі 99,5% дорівнює 0,005 × кількість хвилин, тобто 216 хв для 30 діб. Місячний звіт зберігає заплановані, успішні, невдалі й відсутні слоти.

`burn(W) = (bad slots за W / scheduled slots за W) / 0,005`. Для алертів CloudWatch Application Signals використовує 60-секундний period-based SLO на основі `ApiSlotSuccess` з порогом ≥100, чотири lookback windows і дві composite alarms, кожна поєднує свою пару через AND. Вхідний ряд SLI має закриті 60-секундні слоти за правилом вище, тому пропущений probe витрачає бюджет. При 30-денному місяці 14,4× за годину витрачає приблизно 2% бюджету, 6× за 6 год — 5%. У тесті 5 поганих хвилин за останню годину з 1 поганою в останні 5 хв запускають Critical. Background A02 лишається індикатором продуктивності й 5xx для живих запитів. [CloudWatch SLO](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch-ServiceLevelObjectives.html) · [Google SRE, multiwindow burn rate](https://sre.google/workbook/alerting-on-slos/).

## 4. Доставка, чергування та ескалація

Цільовий receiver — Better Stack Incidents. Alertmanager надсилає HTTPS webhook зі станом firing/resolved, а зовнішні CloudWatch alarms — у Better Stack через SNS HTTPS subscription. Для Critical і Warning використовуються окремі Better Stack інтеграції та політики. У сповіщенні передаються alert ID, severity, ресурс, час, посилання на runbook та dashboard. Токени, signed URL і персональні дані залишаються поза повідомленнями. [Prometheus integration](https://betterstack.com/docs/uptime/prometheus/) · [CloudWatch integration](https://betterstack.com/docs/uptime/aws-cloudwatch/).

| Сигнал | Канал і власник | Реакція від доставки |
|---|---|---|
| Critical | Телефон і Slack `#fileflow-alerts` для primary Operations on-call 24/7. Щотижня призначають primary й backup у розкладі Better Stack. | Ack ≤5 хв, triage ≤10 хв. На 5-й хвилині без ack — телефон backup. На 15-й хвилині без ack або на 30-й хвилині без відновлення — Operations lead та власник компонента. Для A12 залучити Security. |
| Warning | Slack `#fileflow-alerts` і email черговому, зі спрощеним групуванням. | Ack ≤30 хв у робочий час. На 60-й хвилині без ack — backup. Поза зміною Warning передається наступному черговому зранку. Масштабування інциденту підтверджує той, хто прийняв сповіщення. |
| Втрата моніторингу, A10 | Окремий heartbeat Better Stack, 60 с із grace 300 с. Щохвилинний процес надсилає запит лише за наявності в Alertmanager активного `FileFlowWatchdog` від Prometheus. | Відсутність heartbeat понад 6 хв відкриває Critical. Паралельний HTTPS probe CloudWatch відрізняє збій вузла від збою локального стеку. |

У локальному профілі receiver `local-dashboard` доступний на `localhost:9093`. Для опційної доставки локальний профіль використовує [конфігурацію webhook](../../infra/monitoring/alertmanager-webhook.yml). Для корпоративної ескалації монтують site-specific Alertmanager config і URL webhook із runtime secret files. Ідентифікатор джерела та `alertname` у Better Stack використовують для кореляції повторів. Корпоративний фрагмент для маршрутизації має такий вигляд. [Alertmanager config](https://prometheus.io/docs/alerting/latest/configuration/) · [Better Stack heartbeat](https://betterstack.com/docs/uptime/cron-and-heartbeat-monitor/).

```yaml
route:
  receiver: betterstack-warning
  group_by: [alertname, severity]
  group_wait: 30s
  group_interval: 5m
  repeat_interval: 4h
  routes:
    - receiver: local-dashboard
      matchers: ['alertname="FileFlowWatchdog"']
    - receiver: betterstack-critical
      matchers: ['severity="critical"']
      group_wait: 10s
    - receiver: betterstack-warning
      matchers: ['alertname="A14NoProductTraffic"']
      active_time_intervals: [business_hours]
receivers:
  - name: local-dashboard
  - name: betterstack-critical
    webhook_configs:
      - url_file: /run/secrets/betterstack_critical_url
        send_resolved: true
  - name: betterstack-warning
    webhook_configs:
      - url_file: /run/secrets/betterstack_warning_url
        send_resolved: true
time_intervals:
  - name: business_hours
    time_intervals:
      - location: Europe/Kyiv
        weekdays: ['monday:friday']
        times:
          - start_time: '09:30'
            end_time: '18:00'
```

Перед запуском Operations має створити розклад і перевірити firing, ack, неотриманий ack, ескалацію до backup і resolved на тестовому джерелі. Для A10 окремо зупиняють Prometheus, потім Alertmanager і перевіряють пропущений heartbeat. Для receiver щотижня створюють тестовий інцидент у staging та отримують підтвердження доставки обома каналами.

## 5. Runbook-и для критичних алертів

Кроки з Better Stack, зовнішнім сховищем і незалежними перевірками виконуються після налаштування корпоративного профілю. Локально стан правил перевіряють у Prometheus і Alertmanager.

### A01 — API недоступний

1. Підтвердити алерт у Better Stack. Зафіксувати першу невдалу хвилину, build SHA і поточний статус CloudWatch API/storage кроків. Перевірити DNS, TLS і `/health/ready` із мережі поза VM.
2. Якщо VM доступна, перевірити nginx, API liveness і PostgreSQL/MinIO readiness окремо. Звірити O10/O11/O12 з останнім deploy. Зібрати журнали відповідної залежності з request ID.
3. Якщо причина в процесі/релізі, виконати контрольований restart або повернути попередній перевірений digest після звірки міграцій. Для ENOSPC обмежити записи й розширити том. При втраті VM, зони або диска перейти до відновлення на чистій VM за DR.
4. Дочекатися 5 послідовних успішних зовнішніх probes. Перевірити SSO, browse/search і signed GET відомого CLEAN файла з checksum. Записати тривалість, зачеплений scope та використаний бюджет SLO. Закрити інцидент після запису результатів. [DR](./08-resiliency-model.md#5-disaster-recovery-і-межі-slo).

### A04 — worker зупинився або job у FAILED

1. Зафіксувати job kind, вік, спроби, код помилки й анонімізований обсяг черги. Звірити worker logs, lease age, PostgreSQL, S3 і clamd. Для SCAN перевірити версію завантаженої бази та quarantine.
2. Усунути причину. Якщо черга росте, тимчасово обмежити нові uploads. Для перерваної задачі дочекатися expiry lease. Для FAILED security admin повторно запускає задачу після ремонту через Retry.
3. Для COMPLETE звірити єдину версію та квоту. Для SCAN перевірити контрольним файлом CLEAN та інваріант PENDING_SCAN, доки scan не завершився. Для PURGE перевірити hold, очікуваний стан і єдиний ефект в аудиті. Відстежити вік черги ≤900 с та відсутність нових FAILED за 15 хв перед закриттям.

### A08 — прострочена точка відновлення

1. Підтвердити вік останнього перевіреного `snapshotAt` за remote manifest. Перевірити таймер, журнал останнього запуску, staging-space, доступ до PostgreSQL/S3, права запису в backup bucket та доступність окремого ключа для restore.
2. Усунути причину й повторно створити повний зашифрований набір. Перевірити, що API й worker повернулися до ready. Опублікувати remote marker після перевірки архіву та контрольної суми у bucket. За відсутності точки в межах 24 год негайно ескалувати Operations lead порушення RPO.
3. Завантажити новий recovery set під окремою роллю й виконати ізольований restore drill. Звірити SHA-256, посилання БД, відкликання сесій і вік recovery point. Записати фактичні RPO/RTO, update O13 та результат перевірки перед закриттям інциденту. [Backup workflow](../LOCAL_DEVELOPMENT.md#backups-and-recovery-checks).

## 6. Перевірки

| Перевірка | Очікуваний сигнал |
|---|---|
| Зупинити API в staging, потім вимкнути всю VM | A01 локально після 2 хв. CloudWatch і Better Stack доставляють зовнішній Critical і при відмові VM. |
| Подати 5xx/p95 із достатнім API-трафіком і окремо тестову послідовність поганих хвилин | A02 враховує ≥100 відповідей і `for: 10m`. A11 перевіряє обидва вікна кожного рівня. |
| Залишити scan із технічною відмовою, потім подати застарілу дату бази clamd | A03/A04 за порогами; A12 попереджає після 24 год, а за 48 год відсутній перехід у CLEAN. |
| Подати тестові значення RAM, диска, backup age і TLS та запустити restore | A05/A06/A08/A09 переходять за порогами. Позначка O13 відображає snapshot, на якому перевірено повний recovery set. |
| Зупинити scrape, Alertmanager і змоделювати відмову webhook | A10 бачить exporter, зовнішній heartbeat бачить втрату стеку. Повторна доставка і ескалація перевіряються тестовим інцидентом. |
| Переповнити тестовий буфер і подати 0 трафіку в робоче вікно | A13 спрацьовує за приростом counter. A14 спрацьовує зі справними probe та scrape. Вночі доставка A14 не виконується. |

Під час перевірок 22.12.2026 усі чотири джерела метрик відповідали. `promtool` перевірив 17 правил і тести до них. Локальний приймач отримав виклики webhook при відкритті та закритті тестового інциденту. Для корпоративної конфігурації застосовують ці перевірки після налаштування AWS і Better Stack. [Звіт](../VERIFICATION.md#verification-on-2026-12-22) · [RMA workbook](./08-resiliency-model.md#3-rma-workbook).
