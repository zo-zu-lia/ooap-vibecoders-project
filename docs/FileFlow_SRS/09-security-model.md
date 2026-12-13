# Security model — модель загроз

[← До вступу та змісту](../FileFlow_SRS.md)

Дві DFD охоплюють вхід і завантаження файла, а також адресне поширення, скачування й відкликання доступу. Реєстр зіставляє **10 загроз STRIDE** з активами, межами довіри, відповідальними та критеріями перевірки. [Методика OWASP](https://cheatsheetseries.owasp.org/cheatsheets/Threat_Modeling_Cheat_Sheet.html).

## 1. Активи, ролі та межі довіри

| Актив / межа | Що захищаємо | Довірчі припущення |
|---|---|---|
| Файлові байти й історія версій | Конфіденційність, цілісність, можливість відновлення | Власник простору керує доступом, але не може обійти scan або hold. |
| PostgreSQL metadata, ACL, jobs | Правильність зв'язків, квоти, статусів і авторизації | Лише API/worker через обмежені DB-ролі; браузер не має SQL-доступу. |
| Сесія, OIDC state, share token, signed URL | Неможливість підробити користувача чи грант | Усі ці значення є секретами, навіть якщо мають короткий строк дії. |
| Audit та backup | Доказ дій і відновлюваність | API не може переписувати audit або видаляти зовнішні backup. |
| TB1: браузер → public HTTPS endpoint | Недовірені параметри, файли, cookies | Валідація й авторизація на сервері для кожного запиту. |
| TB2: API → IdP / storage | Зовнішня залежність і серверна ідентичність | Перевірений TLS, фіксовані endpoints, мінімальні service credentials. |
| TB3: застосунок → дані і AV | Доступ до PostgreSQL, MinIO та ClamAV | Локально сервіси використовують приватні порти спільної мережі Docker Compose. Розділення мереж та ролей є цільовим контролем. |
| TB4: VM → зовнішній backup / monitoring | Друга адміністративна зона | Окремі credentials, retention і доступ оператора. |

Security admin може керувати політиками та hold, але не отримує права читати всі файли. Root-адміністратор VM — інша, привілейована інфраструктурна роль; файлові ACL застосунку не захищають від скомпрометованого host root. Для dev використовуються лише синтетичні дані.

## 2. Потік F1: вхід, upload і перевірка файла

```mermaid
flowchart LR
    subgraph TB1["TB1: недовірений клієнт"]
        U["Браузер працівника"]
    end
    subgraph TB2["TB2: корпоративний IdP"]
        I["OIDC provider"]
    end
    subgraph APP["Зона застосунку"]
        A["F1 API / BFF"]
        W["Scan worker"]
        V["Ізольований AV"]
    end
    subgraph TB3["TB3: приватні дані"]
        D[("PostgreSQL: sessions, ACL, versions, jobs")]
        S[("S3: unscanned / clean objects")]
        L[("Append-only audit")]
    end
    U <-->|"1 OIDC redirect / code: T01"| I
    U -->|"2 callback + cookie: T01, T03"| A
    A <-->|"3 code exchange: T01"| I
    U -->|"4 upload command + CSRF: T02, T03, T07"| A
    A <-->|"5 ACL, quota, version TX: T02, T08"| D
    A -->|"6 signed PUT: T05"| U
    U -->|"7 multipart bytes: T04, T07"| S
    U -->|"8 complete + manifest: T07, T08"| A
    A -->|"8 підтверджені частини / commit об’єкта: T08"| S
    D -->|"8 claim job"| W
    S -->|"9 bounded stream"| W
    W <-->|"10 scan: T04"| V
    W -->|"11 fenced scan result: T08"| D
    A -->|"12 audit: T09"| L
    W -->|"12 audit: T09"| L
    D -.->|"13 зашифрований recovery set: TB4, T10"| K["Сховище резервних копій"]
```

**Передумови:** активний корпоративний користувач, роль EDITOR/OWNER, чинна сесія та квота. **Результат:** нова версія проходить `PENDING_SCAN → CLEAN/REJECTED`; тільки CLEAN допускається до завантаження. `complete` не означає, що файл уже безпечний.

Unscanned і clean на діаграмі — логічні стани одного приватного сховища. Дозвіл GET створюється лише API після перевірки статусу. Клієнт не обирає довільний object key, bucket або scan status.

## 3. Потік F2: внутрішнє поширення, download і revoke

```mermaid
flowchart LR
    subgraph TB1["TB1: браузери"]
        O["Owner"]
        R["Адресат із SSO-сесією"]
    end
    subgraph APP["Зона застосунку"]
        A["F2 API / BFF"]
    end
    subgraph TB3["TB3: приватні дані"]
        D[("PostgreSQL: grants, recipient, expiry, ACL revision")]
        S[("Private CLEAN object")]
        L[("Audit")]
    end
    O -->|"1 create share: T02, T03"| A
    A -->|"2 token hash / recipient"| D
    A -->|"3 URL fragment: T05"| O
    O -.->|"4 внутрішнє передавання посилання"| R
    R -->|"5 POST resolve + session + CSRF: T02, T05"| A
    A <-->|"6 recipient, expiry, revoke, CLEAN: T06, T08"| D
    A -->|"7 signed GET до 60 с: T05, T06"| R
    R -->|"8 GET bytes: T05"| S
    O -->|"9 revoke: T03, T06"| A
    A -->|"10 exclusive ACL lock + commit"| D
    A -->|"11 append event: T09"| L
```

**Передумови:** share-link створено OWNER для конкретного корпоративного `recipientUserId`; TTL 1–168 год. **Результат:** `resolve` перевіряє не лише токен, а й особу, expiry/revoke, стан файла та найновішу CLEAN-версію. Для share-link застосовується окремий адресний грант; незалежний workspace/ACL-доступ може залишитися після його revoke.

Прямий `GET /files/{fileId}/download-link` проходить таку саму перевірку стану, але використовує workspace/ACL, а не share token. Групові зміни, file permissions і revoke share-link використовують спільні ворота авторизації workspace, щоб нова видача URL не обігнала commit відкликання.

## 4. Реєстр загроз і mitigation plan

**L** оцінює ймовірність: 1 — низька, 2 — середня, 3 — висока. **I** оцінює вплив: 1 — локальний і оборотний, 2 — деградація потоку, 3 — порушення доступу, цілісності або доступності. Бал 9 є критичним, 6 високим, 3–4 середнім, 1–2 низьким. Оцінку зроблено для ввімкненого потоку до застосування перелічених контролів. **P0** — до спільного тестування, **P1** — до реальних корпоративних даних.

| ID / потік / STRIDE | Загроза та сценарій | L×I | Mitigation / пріоритет | Власник і перевірка | Залишковий ризик |
|---|---|---|---|---|---|
| T01 / F1 / S,E | Підроблений callback, replay code, ID token іншого issuer або account confusion | 3×3=9 | P0: OIDC Code + PKCE, одноразові state/nonce з TTL 5 хв, точний redirect URI, перевірки iss/aud/exp/signature, дозволений issuer. Ключ особи — issuer+sub. | Backend: повтор callback, чужий aud, прострочений nonce мають завершитися без сесії. | Компрометація IdP лишається зовнішнім ризиком; MFA задається його політикою. |
| T02 / F1,F2 / E,I | IDOR: заміна fileId/workspaceId/recipientUserId для читання чужих даних чи видачі гранту | 3×3=9 | P0: server-side authorization кожної операції, перевірка зв'язків ресурсів, recipient із сесії, відсутність admin-bypass, параметризований SQL. | Backend: матриця VIEWER/EDITOR/OWNER/SECURITY_ADMIN і два чужі простори, включно з search та versions. | Помилка нового endpoint; потрібні тести авторизації для кожної операції. |
| T03 / F1,F2 / S,T | CSRF або stored XSS через назву файла запускає дії від імені жертви | 3×3=9 | P0: HttpOnly/Secure/SameSite cookie, CSRF на мутаціях, escape тексту, CSP, відсутність HTML-preview недовірених файлів. Downloads — attachment із безпечними headers. | Frontend/backend: чужий Origin і відсутній CSRF відхиляються; назва з HTML не виконує JS. | XSS може діяти в контексті сесії навіть із HttpOnly; потрібне оновлення залежностей. |
| T04 / F1 / T,D,E | Malware, archive bomb або експлойт сканера через завантажений файл | 3×3=9 | P0: карантин до CLEAN, checksum, актуальні AV signatures, ліміти CPU/RAM/часу/розпакування, AV без зовнішньої мережі та без storage credentials. | Worker: безпечний AV test fixture і контрольований archive-limit test у dev; timeout не дає CLEAN. | Антивірус не гарантує виявлення невідомого malware; небезпечний вміст не виконується сервером. |
| T05 / F1,F2 / I,S | Витік share token або signed URL через лог, referrer, браузерну історію чи сторонній скрипт | 3×3=9 | P0: token у fragment і POST body, прибрати fragment через history API, Referrer-Policy no-referrer, no-store, без сторонньої аналітики на share page, редагування логів, hash у БД, GET TTL ≤60 с. | Backend/frontend/operations: перевірити access logs, error traces і response cache на секрети; URL не дає bucket listing. | Скопійований чинний signed URL — bearer capability до expiry; збережену користувачем копію відкликати неможливо. |
| T06 / F2 / T,E | TOCTOU: URL виданий після revoke або доступ залишився через застарілу проєкцію груп | 2×3=6 | P0: спільний ACL row lock, повторна перевірка під lock, без позитивного міжзапитного кешу. Після 240 с наступний запит потребує повторної перевірки через IdP. Без підтвердження нові дозволи й URL не видаються. | Backend: конкурентний revoke/download, видалення групи та окремого персонального гранту. | URL, виданий раніше, діє до expiry; inherited grant може незалежно дозволяти доступ. |
| T07 / F1 / D | Вичерпання диска, квоти чи worker slots багатьма multipart-сесіями | 3×3=9 | P0: файл ≤2 147 483 645 байтів, до 4 паралельних PUT на файл, 20 активних upload глобально як початковий ліміт, атомарні резерви квоти, REST rate limit 120/хв, abort expiry, backpressure за диском. | Backend/operations: паралельні uploads на межі квоти, cleanup orphan, припинення upload до ENOSPC. | Розподілений flood може потребувати лімітів провайдера; підписані PUT мають власні обмеження storage. |
| T08 / F1,F2 / T,E | Застарілий worker або клієнт підміняє scan status, version pointer чи purge state | 2×3=6 | P0: клієнт не задає status/object_key, CAS, UNIQUE, fenced worker update, окремі DB-ролі, immutable bytes, lock hold/purge. | Backend/worker: C2/C4/C5, спроба write в закриті поля, результат зі старим lease відхиляється до запису. | Компрометований worker із чинним доступом до запису потребує ізоляції та ротації ключів. |
| T09 / F1,F2 / R,T | Видалення чи підробка аудиту приховує зміну прав або скачування | 2×3=6 | P1: audit mutation в одному TX з доменною зміною, append-only роль, унікальний effect key, зовнішній export із checksum та окремим delete-доступом. | Operations/security admin: API-role не може UPDATE/DELETE, відсутність audit зупиняє критичну мутацію, export перевіряється при restore. | Host/DB superuser може змінити локальний журнал; checksum без незалежної копії цього не запобігає. |
| T10 / обидва потоки, інфраструктура / I,E,T | Публічний bucket/DB, credential у Git або backup, захоплення VM | 3×3=9 | P0: private bucket, default-deny ingress, SSH keys, DB/AV не публікуються, секрети поза Git, service roles без зайвих delete/admin прав. P1: зашифрований зовнішній backup і регулярні оновлення host/images. | Operations: звірення дозволених ingress-портів за конфігурацією, anonymous GET denied, secret scan репозиторію, restore з окремими ключами. | Одна VM не ізолює дані від host root; реальні дані потребують посиленого операційного контролю. |

## 5. Реалізовані засоби захисту та підготовка до роботи з корпоративними даними

| Загроза | Реалізований захист і результати перевірок | Наступна дія |
|---|---|---|
| T01 | PKCE, state cookie, одноразовий state, nonce і перевірка ID token. Є тести refresh і fail-closed. | Identity admin звіряє issuer/redirect і MFA корпоративного IdP. |
| T02 | Workspace/ACL перевірки в API, матриця доступу й ізоляція пошуку в інтеграційних тестах. | Backend перевіряє негативні сценарії під час додавання нового маршруту. |
| T03 | CSRF, CSP, HttpOnly і SameSite=Lax. `COOKIE_SECURE` керує Secure і HSTS. | Operations вмикає HTTPS і Secure перед зовнішнім доступом; frontend перевіряє вивід назв як тексту. |
| T04 | SHA-256, bounded stream, запити до ClamAV та quarantine до CLEAN. Перевірено недоступний сканер і граничний розмір. | Operations ізолює scanner network і контролює оновлення сигнатур. |
| T05 | Хеш share token, зашифрований replay cache, прибирання fragment, `no-referrer`, `no-store`, 60-секундний GET. | Security admin звіряє редагування логів у TLS edge і storage access logs після розгортання. |
| T06 | ACL lock і revalidation; є тести revoke, expiry та втрати зв’язку з IdP. | Повторити перевірки з корпоративним IdP та цільовим storage. |
| T07 | Атомарна квота, 20 активних upload, точна підписана довжина частини та cleanup expiry. | Operations додає порогове пригальмовування і перевіряє складені піки диска та мережі. |
| T08 | CAS, унікальний `upload_id`, fenced результат і hold/purge lock. Є worker fault tests. | Відокремити DB-повноваження worker та API в цільовому профілі. |
| T09 | Тригер append-only і обмеження DB-ролі. Є тест на UPDATE/DELETE/TRUNCATE. | Налаштувати off-host export, окремий доступ та перевірку під час restore. |
| T10 | Приватний bucket, loopback-порти, захищений recovery archive. У локальній конфігурації API та фоновий обробник використовують спільні облікові дані. | Перед реальними даними ввести least privilege, мережеві межі, шифрування live volumes і перевірений off-host backup. |

Результати існуючих автоматизованих перевірок наведено в [локальному звіті](../VERIFICATION.md#verification-on-2026-12-12). Власник оновлює DFD і threat register при змінах IdP, storage, межі зовнішнього доступу або моделі довіри.

## 6. Межі гарантій та реагування

Для S3 строк signed URL перевіряється на початку запиту; завантаження, розпочате до expiry, може тривати після нього. Отже, 60 с у NFR-10 обмежують можливість почати новий GET, а не тривалість уже відкритого потоку. Вимога миттєво розірвати передачу потребувала б download proxy та зміни архітектури. [AWS: presigned URL expiration](https://docs.aws.amazon.com/AmazonS3/latest/userguide/using-presigned-url.html).

У разі витоку: відкликати сесії/гранти, обмежити видачу нових URL, ротувати скомпрометовані service credentials, зберегти audit evidence і перевірити охоплені об'єкти. Не видаляти журнали або байти для «приховування» інциденту. Модель зберігання evidence і строків наведена в [data model](./07-data-model.md), відповідальні та сповіщення — у [monitoring model](./12-monitoring-alerting-model.md).
