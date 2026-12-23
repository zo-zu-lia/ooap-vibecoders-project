# Data model — модель даних

[← До вступу та змісту](../FileFlow_SRS.md)

Реляційна модель FileFlow охоплює **16 основних сутностей** і службові таблиці. ER-діаграми та словник спираються на поточну [SQL-схему](../../app/schema.sql). Політика зберігання описує чинні правила FileFlow та окремо визначає заплановані строки й процедури очищення.

## 1. Межі та джерела істини

PostgreSQL зберігає метадані, права, стани, чергу й аудит. Приватне S3-сумісне сховище зберігає байти. IdP є джерелом корпоративної ідентичності; локальні користувачі й групи — його проєкція. Усі часові поля зберігаються як `timestamptz` у UTC, розміри — як `bigint` у байтах, ідентифікатори — UUID.

Назви таблиць нижче — внутрішня схема. Зовнішні JSON-поля і статуси залишаються визначеними в [OpenAPI](../FileFlow_OpenAPI.yaml). `principals`, `principal_members` і `storage_objects` деталізують раніше описані групові права та спільні посилання версій на об'єкт; нових публічних REST-операцій вони не додають.

## 2. ER-діаграми

### 2.1. Файли, версії та сховище

```mermaid
erDiagram
    WORKSPACES ||--o{ FOLDERS : contains
    FOLDERS o|--o{ FOLDERS : parent_of
    FOLDERS ||--o{ FILES : contains
    WORKSPACES ||--o{ FILES : scopes
    WORKSPACES ||--o{ UPLOAD_SESSIONS : scopes
    UPLOAD_SESSIONS o|--o| FILE_VERSIONS : commits
    FILES ||--o{ FILE_VERSIONS : has
    STORAGE_OBJECTS ||--o{ FILE_VERSIONS : referenced_by
    WORKSPACES ||--o{ STORAGE_OBJECTS : accounts_for
    FOLDERS ||--o{ UPLOAD_SESSIONS : destination
    FILES o|--o{ UPLOAD_SESSIONS : targets
    FILES ||--o{ FILE_PERMISSIONS : grants
    FILES ||--o{ SHARE_LINKS : shared_by
    WORKSPACES {
        uuid id PK
        bigint quota_bytes
        bigint used_bytes
        bigint reserved_bytes
        int retention_days
        bigint acl_revision
    }
    FOLDERS {
        uuid id PK
        uuid workspace_id FK
        uuid parent_id FK
        string name
    }
    FILES {
        uuid id PK
        uuid workspace_id FK
        uuid folder_id FK
        string name
        int latest_version_no
        string purge_state
        datetime deleted_at
        datetime purge_at
        boolean legal_hold
    }
    FILE_VERSIONS {
        uuid file_id PK, FK
        int version_no PK
        uuid object_id FK
        uuid upload_id FK, UK
        string scan_status
        uuid created_by FK
        datetime created_at
    }
    STORAGE_OBJECTS {
        uuid id PK
        uuid workspace_id FK
        string object_key UK
        bigint size_bytes
        string sha256
        string state
    }
    UPLOAD_SESSIONS {
        uuid id PK
        uuid workspace_id FK
        uuid folder_id FK
        uuid file_id FK
        uuid actor_id FK
        string storage_upload_id
        int expected_version_no
        string state
        datetime expires_at
    }
    FILE_PERMISSIONS {
        uuid file_id PK, FK
        uuid user_id PK, FK
        string role
    }
    SHARE_LINKS {
        uuid id PK
        uuid file_id FK
        uuid recipient_user_id FK
        uuid created_by FK
        string secret_hash UK
        int ttl_hours
        datetime expires_at
        datetime revoked_at
    }
```

На старті upload нового файла `upload_sessions.file_id` порожній. Після commit `file_versions.upload_id` унікальний для одного upload. Версії, додані відновленням, можуть мати порожній `upload_id`. Зв’язок `0..*` допускає створення файлового рядка до вставки версії в межах транзакції. Після фізичного видалення вмісту FileFlow зберігає метадані файла та його версій для аудиту.

### 2.2. Ідентичність і службові дані

```mermaid
erDiagram
    USERS o|--|| PRINCIPALS : user_identity
    PRINCIPALS ||--o{ PRINCIPAL_MEMBERS : group_contains
    USERS ||--o{ PRINCIPAL_MEMBERS : belongs_to_group
    PRINCIPALS ||--o{ MEMBERSHIPS : receives
    WORKSPACES ||--o{ MEMBERSHIPS : grants
    USERS ||--o{ SESSIONS : opens
    USERS ||--o{ IDEMPOTENCY_RECORDS : invokes
    USERS o|--o{ AUDIT_EVENTS : initiates
    WORKSPACES o|--o{ AUDIT_EVENTS : scopes
    UPLOAD_SESSIONS o|--o{ JOBS : schedules
    USERS {
        uuid id PK
        string idp_issuer
        string idp_subject
        string email
        string status
    }
    PRINCIPALS {
        uuid id PK
        string kind
        uuid user_id FK, UK
        string idp_group_key
    }
    PRINCIPAL_MEMBERS {
        uuid group_principal_id PK, FK
        uuid user_id PK, FK
        datetime synced_at
    }
    MEMBERSHIPS {
        uuid workspace_id PK, FK
        uuid principal_id PK, FK
        string role
    }
    SESSIONS {
        string id_hash PK
        uuid user_id FK
        string csrf_token
        string refresh_token_encrypted
        datetime identity_checked_at
        datetime last_seen_at
        datetime expires_at
        datetime revoked_at
    }
    JOBS {
        uuid id PK
        uuid upload_id FK
        uuid target_id
        bigint generation
        string kind
        string state
        int attempts
        uuid lease_token
        datetime lease_until
        datetime next_run_at
    }
    IDEMPOTENCY_RECORDS {
        uuid actor_id PK, FK
        string operation PK
        uuid key PK
        string request_hash
        jsonb response
        string response_encrypted
        int status
        datetime expires_at
    }
    AUDIT_EVENTS {
        uuid id PK
        uuid actor_id FK
        uuid workspace_id FK "audit_workspace: 1-ша колонка"
        string action
        uuid target_id
        string result
        uuid request_id
        datetime created_at "audit_workspace: 2-га колонка"
        string effect_key UK
    }
```

На діаграмах наведено основні зв’язки; повний перелік FK є в SQL. `principals.kind=USER` використовує `user_id`, а `GROUP` — `idp_group_key`. `audit_events.actor_id=NULL` позначає системну подію. `workspace_id` в аудиті необов’язковий для глобальних дій. Позначки `audit_workspace` показують порядок полів складеного індексу `(workspace_id, created_at)`. Поліморфні `target_id` у jobs та аудиті інтерпретуються за `kind` або `action`.

## 3. Словник сутностей та обмеження

| Сутність | Призначення й основні обмеження |
|---|---|
| `users` | Локальна ідентичність; `UNIQUE(idp_issuer, idp_subject)`. Email не є ключем авторизації; паролів немає. |
| `principals` | Єдиний FK для користувача або групи; CHECK взаємовиключних `user_id`/`idp_group_key`, унікальна група в межах issuer. |
| `principal_members` | Членство користувача в групі зі складеним первинним ключем. Вкладені групи не підтримуються. Синхронізація змінює ACL revision відповідних просторів. |
| `memberships` | Роль `VIEWER/EDITOR/OWNER` у просторі; PK `(workspace_id, principal_id)`. Глобальна `SECURITY_ADMIN` не дає файлового гранту. |
| `sessions` | Хеш session ID, `csrf_token`, необов’язковий `refresh_token_encrypted`, час перевірки особи `identity_checked_at`, `last_seen_at`, `expires_at`, `revoked_at`; індекс за користувачем. |
| `workspaces` | Політика й облік квоти; `used_bytes >= 0`, `reserved_bytes >= 0`, `retention_days` від 1 до 365. Зменшення квоти нижче зайнятого й зарезервованого обсягу відхиляється. |
| `folders` | Дерево одного workspace; батько того самого workspace, цикли заборонені. Унікальна нормалізована назва серед дітей, з окремою перевіркою кореня. |
| `files` | Логічний файл, номер останньої зарезервованої версії, `deleted_at`, `purge_at`, `legal_hold`. Стани `ACTIVE/TRASHED/PURGING/PURGED`. |
| `file_versions` | PK `(file_id, version_no)`. Вміст незмінний; scan переходить із `PENDING_SCAN` у `CLEAN` або `REJECTED`. `downloadableVersionNo` обчислюється як найбільший CLEAN-номер. |
| `storage_objects` | Один фізичний об'єкт: випадковий `object_key`, розмір і SHA-256. Restore може посилатися на той самий об'єкт у межах одного файла. Міжфайлової дедуплікації немає. |
| `upload_sessions` | Автор, ціль, очікуваний номер версії, manifest, резерв і результат. Внутрішні `INITIATING` та `COMPLETING` підтримують відновлення; публічний статус визначає [OpenAPI](../FileFlow_OpenAPI.yaml). |
| `file_permissions` | PK `(file_id, user_id)`, роль `VIEWER/EDITOR`. Видалення правила не скасовує незалежний membership. |
| `share_links` | Адресат, автор, хеш токена, початковий строк `ttl_hours` для нових посилань, час завершення дії і відкликання. Токен не записується відкритим текстом у таблицю або лог. |
| `jobs` | `COMPLETE/SCAN/PURGE/CLEANUP`, стани `QUEUED/RUNNING/DONE/FAILED`, до 3 спроб на цикл. Унікальний ключ `(kind,target_id,generation)`; lease із fencing token. |
| `idempotency_records` | PK `(actor_id,operation,key)`; хеш запиту, HTTP-статус і відповідь. Чутливі відповіді шифруються. Complete додатково зберігає ключ і хеш у власній upload-сесії. |
| `audit_events` | Append-only, унікальний `effect_key` для повторюваних фонових дій. Індекси `(created_at,id)` та `(workspace_id,created_at)`. |

Складені FK `(folder_id,workspace_id)` захищають належність файла й upload до простору. Для батьківської папки діє такий самий складений FK. Зв’язок із версією та об’єктом також перевіряє застосунок під час транзакції. Черга використовує індекс `(state,next_run_at)`; lookup CLEAN-версій — `(file_id,scan_status,version_no)`.

Службові таблиці `oidc_states` та `rate_limits` підтримують вхід і ліміти. `app_metadata` зберігає прапори ініціалізації; `observability_scans` та `observability_job_failures` — стійкі лічильники. `analytics_events`, `analytics_actor_day` і `analytics_daily` описані в [моделі аналітики](./11-analytics-model.md).

## 4. Атомарність і consistency

1. **Квота:** під блокуванням рядка workspace перевірити `used_bytes + reserved_bytes + requested_bytes <= quota_bytes`. Створення сесії резервує обсяг; commit версії переводить резерв у використання. Резерв звільняється лише після підтвердженого abort/delete або переходить в облік cleanup, доки байти ще існують.
2. **Версії:** CAS за `expectedVersionNo`, INSERT версії, job і audit — одна коротка транзакція. У конкурентних complete рівно один резервує наступний номер. Restore додає нову логічну версію, але не дублює фізичні байти та їхній облік.
3. **ACL:** один рядок `workspaces.acl_revision` є воротами авторизації: видача URL бере `FOR SHARE`, усі зміни membership, груп і файлових грантів — `FOR UPDATE`. Повторна перевірка прав відбувається після отримання блокування. FileFlow перевіряє дозвіл для кожного запиту окремо.
4. **Purge:** перехід `TRASHED → PURGING` і перевірка hold виконуються під одним блокуванням файла. Встановлення hold після початку `PURGING` відхиляється з `409`. Нове посилання/restore не може приєднати версію до файла, що видаляється. Фізичний об'єкт видаляється лише коли всі його посилання належать файлу, який успішно перейшов у purge.
5. **Дві системи зберігання:** PostgreSQL і S3 не мають спільного commit. Спершу приватний об'єкт збирається в S3, потім транзакція публікує PENDING_SCAN-метадані. Після розриву між кроками reconciler перевіряє `object_key`, upload і версії та завершує операцію або прибирає orphan. Відсутність запису в одному запиті не є достатньою підставою для delete: враховується незавершена complete-операція.

Права, квота й version CAS читаються або змінюються на PostgreSQL primary з блокуваннями потрібних рядків. Scan, cleanup і аналітика сходяться асинхронно. Після неоднозначної S3-відповіді повтор перевіряє стан конкретного об’єкта; це описують [сценарії R07, R14 і R15](./08-resiliency-model.md#3-rma-workbook).

## 5. Consensus, batching і streaming

| Питання | Рішення для FileFlow | Межа застосування |
|---|---|---|
| **Consensus** | Один PostgreSQL primary є єдиним арбітром змін. Окремі Raft/Paxos або розподілені голосування не потрібні; workers узгоджують володіння job через транзакції. | Один primary не є відмовостійким кластером. У разі його втрати запис зупиняється; автоматичного failover немає. |
| **Batching** | Worker claim-ить одну готову задачу за транзакцію. Між задачами worker перевіряє, чи минуло 30 с від попереднього циклу звіряння. За один цикл розглядає до 100 кандидатів кожного типу: expiry/cleanup, завислі complete та purge. | Локальний API кожні 5 хв перераховує останні 8 завершених діб аналітики. Ліміти й перенесення розрахунків у цільовому профілі визначено в [моделі аналітики](./11-analytics-model.md#6-ізоляція-аналітичного-навантаження). |
| **Streaming** | Браузер передає частини по 8 MiB, до 4 одночасно для файла. Worker читає об’єкт порціями по 256 KiB, обчислює SHA-256 і передає байти ClamAV. | FileFlow приймає файли розміром до 2 147 483 645 байтів. Граничний сценарій перевірено наскрізно. [Звіт](../VERIFICATION.md#verification-on-2026-12-12). |
| **Consistency** | PostgreSQL гарантує атомарність метаданих; запис байтів, scan і reconciliation мають окремі межі commit. | Jobs можуть виконуватися повторно. Ідемпотентні переходи й fencing захищають кінцевий ефект. |

`FOR UPDATE SKIP LOCKED` застосовується для claim черги. Перевірки прав і квоти використовують явні блокування відповідних рядків. [PostgreSQL SELECT](https://www.postgresql.org/docs/current/sql-select.html#SQL-FOR-UPDATE-SHARE).

## 6. Класифікація та data retention policy

**Internal** — технічні дані для команди. **Confidential** — корпоративні метадані, персональні атрибути й файлові байти з доступом за ACL. **Restricted** — секрети, аудит, вилучені з доступу небезпечні файли та відновлювані копії. Строки в останньому стовпці є проєктними параметрами FileFlow.

| Дані / клас | Де й хто має доступ | Початок відліку й чинні правила FileFlow | Запланована дія після строку / власник |
|---|---|---|---|
| Профілі, email, групи / Confidential | PostgreSQL, FileFlow та служба ідентичності | Статус і групи звіряються з IdP; локальні рядки зберігаються | Через 30 днів після деактивації прибрати прямі ідентифікатори, зберегти стабільний ID для історії. Identity admin. |
| Сесії, CSRF, OIDC state / Restricted | PostgreSQL і браузер, BFF | Сесія 8 год або 30 хв бездіяльності; OIDC state 5 хв, одноразове споживання та видалення прострочених state під час login | Щоденне очищення прострочених/відкликаних сесій. Backend. |
| Простори, папки та ACL / Confidential | PostgreSQL, ролі простору | Зберігаються поки існує ресурс. Revoke діє на нові запити після commit | При деактивації ресурсу переглянути гранти та залишити історію в аудиті. Owner. |
| Версії й байти / Confidential; REJECTED / Restricted | PostgreSQL і приватний S3, лише дозволені CLEAN для користувача | Від delete рахується `purge_at`; типовий строк 30 діб, політика 1–365. Worker фізично видаляє байти, позначає об’єкти DELETED, зменшує квоту й переводить файл у PURGED. Рядки версій і tombstone залишаються | Через 365 днів від події `FILE_PURGED` контрольовано вилучити запис файла й метадані його версій після звіряння посилань. Якщо записи потрібні для активного розслідування, видалити після його закриття. Storage owner погоджує виняток із security admin. |
| Legal hold / Restricted | PostgreSQL та аудит, security admin | Діє від commit до явного зняття. Утримує всі пов’язані версії, включно з REJECTED | Після зняття знову застосувати `purge_at`. Security admin. |
| Незавершені uploads і відомі orphan / Confidential | PostgreSQL, MinIO, worker | TTL upload 24 год. Worker шукає кандидатів між задачами з інтервалом від 30 с. Резерв звільняється після підтвердженого abort/delete | Зіставляти inventory для об’єктів без відомої сесії та підтверджувати відсутність committed references. Storage owner. |
| Share links / Restricted | PostgreSQL із хешем, BFF; токен у адресата | TTL 1–168 год; expiry/revoke закриває resolve. Метадані й хеш лишаються в БД | Через 30 днів від expiry/revoke прибрати хеш і службові поля. Backend. |
| Кеш ідемпотентності / Restricted | PostgreSQL, BFF | 24 год; загальний прострочений запис прибирається при зверненні до ключа. Секретна відповідь шифрується | Додати періодичний cleanup; зберегти окремий інваріант «одна версія на upload». Backend. |
| Аудит / Restricted | PostgreSQL, security admin | Append-only. Ротація аудиту ще не налаштована | 365 днів від події, окремий механізм контрольованого видалення; зафіксований hold для розслідування. Security admin. |
| Події аналітики / Confidential; агрегати / Internal | PostgreSQL, сервісні ролі для сирих подій. OWNER і security admin отримують агрегати в межах дозволеного scope | Сирі події за 30 днів, псевдоніми `analytics_actor_day` за 35 завершених діб і поточну, добові агрегати за 180 днів. Очищення в циклі проєкції | Обмежити доступ до псевдонімів окремою службовою роллю. Аналітики отримують тільки підсумки без ID працівників та файлів. |
| Операційні логи й метрики / Internal | Docker і Prometheus, оператори | API/worker `json-file` 10 MiB × 3; TSDB 30 діб, ліміт 1 GB | 14 днів для централізованих логів після їхнього підключення. Operations. |
| Recovery sets / Restricted | Зашифровані локальні архіви, operations | 30 діб; ротація після успішного створення архіву. Ключ зберігається окремо від off-host копії під час її перенесення | Налаштувати off-host зберігання; перед публікацією restore звірити purge/revoke і анулювати сесії. Operations + security admin. |

Видалення розділене на втрату доступу, фізичне очищення та старіння резервних копій. Доступ до TRASHED закривається під час delete. Після `purge_at` і перевірки hold worker вилучає байти зі сховища. FileFlow залишає запис файла та метадані версій у PostgreSQL для аудиту. Запланований строк їх зберігання становить 365 днів від успішного purge. Перед очищенням Storage owner звіряє посилання з upload-сесій, задач, ACL і share links та зберігає агрегати без ідентифікаторів файлів. Історичні архіви старіють за власною політикою. Для recovery процедуру звіряння зібрано в [моделі стійкості](./08-resiliency-model.md#5-disaster-recovery-і-межі-slo).

## 7. Перевірки моделі

- Дві сесії не можуть сумарно зарезервувати більше квоти; повтор complete не змінює лічильник удруге.
- Новий файл не з'являється до commit, а download не видається до CLEAN.
- Restore створює новий номер і не змінює байти попередньої версії.
- Зміна групового або персонального доступу бере той самий ACL lock, що й видача URL.
- Expiry токенів/сесій працює навіть без cleanup; cleanup відповідає лише за фізичне прибирання.
- Тести перевіряють блокування видалення через legal hold, відновлення до `purge_at` та відмову в новому hold і відновленні після переходу в `PURGING`. Одночасний запуск цих операцій залишається окремим сценарієм R13. Під час пробного відновлення резервної копії скрипт анулює відновлені сесії.

Квота, lease fencing, cleanup, hold і безпечний повтор complete мають інтеграційне покриття. [Worker tests](../../tests/test_worker_integration.py) · [Локальний звіт](../VERIFICATION.md#verification-on-2026-12-22).
