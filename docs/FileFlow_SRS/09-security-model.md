# Security model — модель загроз

[← До вступу та змісту](../FileFlow_SRS.md)

Дві DFD охоплюють вхід і завантаження файла, а також адресне поширення, скачування й відкликання доступу. Реєстр зіставляє **15 загроз STRIDE** з активами, межами довіри, відповідальними та критеріями перевірки. [Методика OWASP](https://cheatsheetseries.owasp.org/cheatsheets/Threat_Modeling_Cheat_Sheet.html).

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
    subgraph TB4["TB4: зовнішні операційні залежності"]
        K[("Сховище резервних копій")]
        Z["Registry / mirror сигнатур"]
    end
    D -.->|"13 metadata для зашифрованого backup: T10"| K
    S -.->|"13 об’єкти для зашифрованого backup: T10"| K
    Z -->|"14 перевірені digests: T14"| A
    Z -->|"14 перевірені сигнатури: T04, T14"| V
```

**Передумови:** активний корпоративний користувач, роль EDITOR/OWNER, чинна сесія та квота. **Результат:** нова версія проходить `PENDING_SCAN → CLEAN/REJECTED`; тільки CLEAN допускається до завантаження. `complete` не означає, що файл уже безпечний.

Unscanned і clean на діаграмі — логічні стани одного приватного сховища. Дозвіл GET створюється лише API після перевірки статусу. Клієнт не обирає довільний object key, bucket або scan status.

## 3. Потік F2: внутрішнє поширення, download і revoke

```mermaid
flowchart LR
    subgraph TB1["TB1: браузери"]
        O["Owner"]
        R["Адресат із SSO-сесією"]
        H["SECURITY_ADMIN"]
    end
    subgraph APP["Зона застосунку"]
        A["F2 API / BFF"]
    end
    subgraph TB3["TB3: приватні дані"]
        D[("PostgreSQL: grants, recipient, expiry, ACL revision")]
        S[("Private CLEAN object")]
        L[("Audit")]
        Q[("Агрегати аналітики")]
    end
    O -->|"1 create share: T02, T03"| A
    A -->|"2 token hash / recipient"| D
    A -->|"3 URL fragment: T05"| O
    O -.->|"4 внутрішнє передавання посилання"| R
    R -->|"5 POST resolve + session + CSRF: T02, T05"| A
    A <-->|"6 recipient, expiry, revoke, CLEAN: T06, T08"| D
    A -->|"7 signed GET до 60 с: T05, T06"| R
    A -->|"7 direct signed GET до 60 с: T06, T12"| O
    R -->|"8 GET bytes: T05, T12, T13"| S
    O -->|"8 direct signed GET: T12, T13"| S
    O -->|"9 revoke: T03, T06"| A
    A -->|"10 exclusive ACL lock + commit"| D
    A -->|"11 append event: T09"| L
    H -->|"12 legal hold / global reports: T11, T15"| A
    A <-->|"12 hold / approval / ACL: T08, T11"| D
    A -->|"13 append access event / read audit: T09, T15"| L
    O -->|"13 workspace reports: T15"| A
    A <-->|"13 authorized aggregates: T11, T15"| Q
```

**Передумови:** share-link створено OWNER для конкретного корпоративного `recipientUserId`; TTL 1–168 год. **Результат:** `resolve` перевіряє не лише токен, а й особу, expiry/revoke, стан файла та найновішу CLEAN-версію. Для share-link застосовується окремий адресний грант; незалежний workspace/ACL-доступ може залишитися після його revoke.

Прямий `GET /files/{fileId}/download-link` проходить таку саму перевірку стану, але використовує workspace/ACL, а не share token. Групові зміни, file permissions і revoke share-link використовують спільні ворота авторизації workspace, щоб нова видача URL не обігнала commit відкликання.

## 4. Реєстр загроз і mitigation plan

**Ймовірність L (1–5)** залежить від доступності шляху та передумов. 1 — винятковий доступ і кілька незалежних помилок, 2 — спеціальні умови або привілейований доступ, 3 — реалістичний шлях для авторизованого користувача чи через одну конфігураційну помилку, 4 — доступний широкий клас користувачів або повторювана можливість, 5 — зовнішній чи повсякденний шлях із низькими передумовами.

**Вплив I (1–5)** визначають масштабом і відновлюваністю. 1 — незначний, 2 — оборотний для окремої операції, 3 — окремий файл, обліковий запис або потік, 4 — кілька користувачів, workspace чи привілейована функція, 5 — міжпросторовий/системний витік, захоплення або втрата даних. **Ризик = L × I**: 1–4 низький, 5–9 середній, 10–15 високий, 16–25 критичний.

«До» оцінює потік до наведених контролів, «Після» — за умови виконання й перевірки всього пакета контролів у рядку. P0 закривається до спільного тестування корпоративного профілю, P1 — до першого використання корпоративних даних. P0 охоплює всі критичні загрози та обов’язкові інваріанти ACL/revoke, приватності сховища й межі походження. Усередині дедлайну роботи ранжують за балом «До», далі за балом «Після», впливом «Після» й номером ID. Якщо перевірка контролю ще відкрита, для рішення про допуск використовують оцінку «До». Порядок P0: T02, T04, T12, T01, T08, T03, T05, T15, T10, T06, T13. Порядок P1: T14, T11, T07, T09. Security lead погоджує залишкові високі ризики T02, T04, T12 і T14 перед запуском.

| ID / потік / STRIDE | Загроза та сценарій | До, L×I | Mitigation / пріоритет | Власник і перевірка | Після, L×I і залишковий сценарій |
|---|---|---|---|---|---|
| T01 / F1 / S,E | Підроблений callback, replay code, ID token іншого issuer або account confusion | 4×5=20 | P0: OIDC Code + PKCE, одноразові state/nonce з TTL 5 хв, точний redirect URI, перевірки iss/aud/exp/signature, дозволений issuer. Ключ особи — issuer+sub. | Backend: повтор callback, чужий aud, прострочений nonce мають завершитися без сесії. | **1×5=5**. Компрометація IdP лишається зовнішнім ризиком; MFA задається його політикою. |
| T02 / F1,F2 / E,I | IDOR: заміна fileId/workspaceId/recipientUserId для читання чужих даних чи видачі гранту | 5×5=25 | P0: server-side authorization кожної операції, перевірка зв'язків ресурсів, recipient із сесії, відсутність admin-bypass, параметризований SQL. | Backend: матриця VIEWER/EDITOR/OWNER/SECURITY_ADMIN і два чужі простори, включно з search та versions. | **2×5=10**. Помилка нового endpoint; потрібні тести авторизації для кожної операції. |
| T03 / F1,F2 / S,T | CSRF або stored XSS через назву файла запускає дії від імені жертви | 4×4=16 | P0: HttpOnly/Secure/SameSite cookie, CSRF на мутаціях, escape тексту, CSP, відсутність HTML-preview недовірених файлів. Downloads — attachment із безпечними headers. | Frontend/backend: чужий Origin і відсутній CSRF відхиляються; назва з HTML не виконує JS. | **2×4=8**. XSS може діяти в контексті сесії навіть із HttpOnly; потрібне оновлення залежностей. |
| T04 / F1 / T,D,E | Malware, archive bomb або експлойт сканера через завантажений файл | 5×5=25 | P0: карантин до CLEAN, checksum, актуальні AV signatures, ліміти CPU/RAM/часу/розпакування, AV без зовнішньої мережі та без storage credentials. | Worker: безпечний AV test fixture і контрольований archive-limit test у dev; timeout не дає CLEAN. | **2×5=10**. Антивірус не гарантує виявлення невідомого malware; небезпечний вміст не виконується сервером. |
| T05 / F1,F2 / I,S | Витік share token або signed URL через лог, referrer, браузерну історію чи сторонній скрипт | 4×4=16 | P0: token у fragment і POST body, прибрати fragment через history API, Referrer-Policy no-referrer, no-store, без сторонньої аналітики на share page, редагування логів, hash у БД, GET TTL ≤60 с. | Backend/frontend/operations: перевірити access logs, error traces і response cache на секрети; URL не дає bucket listing. | **2×3=6**. Скопійований чинний signed URL — bearer capability до expiry; збережену користувачем копію відкликати неможливо. |
| T06 / F2 / T,E | TOCTOU: URL виданий після revoke або доступ залишився через застарілу проєкцію груп | 3×5=15 | P0: спільний ACL row lock, повторна перевірка під lock, без позитивного міжзапитного кешу. Після 240 с наступний запит потребує повторної перевірки через IdP. Без підтвердження нові дозволи й URL не видаються. | Backend: конкурентний revoke/download, видалення групи та окремого персонального гранту. | **1×4=4**. URL, виданий раніше, діє до expiry; inherited grant може незалежно дозволяти доступ. |
| T07 / F1 / D | Вичерпання диска, квоти чи worker slots багатьма multipart-сесіями | 4×3=12 | P1: файл ≤2 147 483 645 байтів, до 4 паралельних PUT на файл, 20 активних upload глобально як початковий ліміт, атомарні резерви квоти, REST rate limit 120/хв, abort expiry, цільове пригальмовування за тиском на диск. | Backend/operations: паралельні uploads на межі квоти, cleanup orphan, припинення upload до ENOSPC. | **2×3=6**. Розподілений flood може потребувати лімітів провайдера; підписані PUT мають власні обмеження storage. |
| T08 / F1,F2 / T,E | Застарілий worker або клієнт підміняє scan status, version pointer чи purge state | 4×5=20 | P0: клієнт не задає status/object_key, CAS, UNIQUE, fenced worker update, окремі DB-ролі, immutable bytes, lock hold/purge. | Backend/worker: C2/C4/C5, спроба write в закриті поля, результат зі старим lease відхиляється до запису. | **1×5=5**. Компрометований worker із чинним доступом до запису потребує ізоляції та ротації ключів. |
| T09 / F1,F2 / R,T | Видалення чи підробка аудиту приховує зміну прав або скачування | 3×4=12 | P1: audit mutation в одному TX з доменною зміною, append-only роль, унікальний effect key, зовнішній export із checksum та окремим delete-доступом. | Operations/security admin: API-role не може UPDATE/DELETE, відсутність audit зупиняє критичну мутацію, export перевіряється при restore. | **1×4=4**. Host/DB superuser може змінити локальний журнал; checksum без незалежної копії цього не запобігає. |
| T10 / обидва потоки, інфраструктура / I,E,T | Публічний bucket/DB, credential у Git або backup, захоплення VM | 3×5=15 | P0: private bucket, default-deny ingress, SSH keys, DB/AV не публікуються, секрети поза Git, service roles без зайвих delete/admin прав. Зашифрований зовнішній backup і регулярні оновлення host/images. | Operations: звірення дозволених ingress-портів за конфігурацією, anonymous GET denied, secret scan репозиторію, restore з окремими ключами. | **1×5=5**. Одна VM не ізолює дані від host root; реальні дані потребують посиленого операційного контролю. |
| T11 / F2 / R,T,E | SECURITY_ADMIN використовує legal hold без підстави, блокує purge або масово переглядає глобальні агрегати | 3×4=12 | P1. Для hold зберігати причину й ID справи, після запиту вимагати підтвердження іншого security admin; діяти за чинним file lock. Розділити повноваження hold та глобальної аналітики між окремими permission grants. Аудитувати перегляд глобального scope та переглядати активні hold щомісяця. | Security lead. Перевірити self-approval, незалежний дозвіл, відхилення hold після PURGING і наявність audit events для глобального scope. | **2×4=8**. Змова погоджувачів і перегляд даних у межах наданих прав. |
| T12 / F2 / I,R | OWNER серійно видає URL або скачування дозволених файлів скомпрометованим обліковим записом | 4×5=20 | P0. Лічильники видачі URL за користувачем і workspace та виданих байтів на storage edge. Для кореляції видачі з передаванням API та edge фіксують однаковий keyed HMAC підпису URL. Підпис і signed query вилучають із журналів. Початковий поріг інциденту ≥100 унікальних файлів або ≥5 GiB за 10 хв. Ліміт видачі, step-up MFA для підтвердженого легітимного експорту, призупинення нових URL та revoke сесії за рішенням чергового. | Backend / Security. Прогнати тестовий пакет файлів, підтвердити виявлення, блокування нової видачі та кореляцію з audit без збереження signed query. | **3×4=12**. Повільне копіювання в рамках ACL або використання розподілених облікових записів. |
| T13 / F2 / S,I,E | Storage віддає користувацький HTML. Спільний origin або same-site з широкими cookies, довіреним CORS чи помилковою перевіркою Origin може створити шлях до XSS, CSRF чи session abuse | 3×5=15 | P0. Окремий registrable domain для storage. Host-only cookies для app, точний CORS allowlist тільки для app origin, без credentialed CORS на storage. На GET edge примусово встановити attachment, `application/octet-stream`, `X-Content-Type-Options: nosniff`, `Content-Security-Policy: sandbox; default-src 'none'` і `Cache-Control: private, no-store`. | Frontend / Operations. Перевірити TLS, відсутність app cookie на storage, неактивність безпечного HTML fixture і ті самі заголовки на redirect/error маршрутах storage. | **1×3=3**. Локальне відкриття файла або помилка окремого downstream viewer. |
| T14 / F1,F2 / T,E,D | Компрометація Python-залежності, базового образу, registry або каналу оновлення AV | 3×5=15 | P1. Lock із hashes, pinned image digests, SBOM і перевірена provenance та підписи при promotion. Оновлення AV через офіційний freshclam з перевіркою бази й reload, контроль віку завантаженої бази через A12. Відкат до останніх перевірених digests і сигнатур у межах порога свіжості. | Release / Security. CI відхиляє невідомий digest або непідтверджену збірку, staging тестує update/reload та поріг R22. | **2×5=10**. Компрометація довіреного upstream або чинного підписувача. |
| T15 / F2 / I,R | Дані аудиту чи аналітики дозволяють ідентифікувати працівника через actor ID, малу когорту, різницю зрізів або неконтрольований експорт | 4×4=16 | P0. Аудит і аналітика мають окремі дозволи. OWNER бачить агрегати свого workspace. Корпоративний dashboard показує метрики, зрізи, кроки й знаменники лише для груп ≥5 для всіх ролей. Для малих клітинок застосувати додаткове приховування підсумків, фіксовані періоди й обмежені розрізи. Читання та експорт аудиту журналюються. Експорт зі строком дії дозволяється лише за службовою підставою. | Security / Data. Два workspaces і когорти з 4 та 5 учасників; перевірити різницю підсумків, заборону actor-level export з dashboard і запис привілейованого доступу. | **2×3=6**. Повторна ідентифікація за зовнішнім контекстом або погоджений доступ до доказів. |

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

## 6. Покриття STRIDE по елементах DFD

S — підміна ідентичності, T — зміна даних, R — заперечення дії, I — витік, D — відмова в обслуговуванні, E — підвищення привілеїв. Рядки охоплюють кожен вузол двох DFD та об’єднують зв’язки за активом. Позначка «—» означає, що елемент не має відповідної функції в цьому потоці. Для стану або передачі, яку журналює API чи worker, R указано в рядку власника журналу.

| DFD / вузли або зв’язки | S | T | R | I | D | E |
|---|---|---|---|---|---|---|
| F1 U: браузер; 1, 2, 4, 6, 7, 8 | T01, T03 | T03, T07 | T09 | T05 | T07 | T02, T03 |
| F1 I: IdP; 1, 3 | T01 | T01 | T09 | T05 | R01 | T01 |
| F1 A: API/BFF; 2–8, 12 | T01, T03 | T03, T08 | T09 | T02, T05 | T07 | T02 |
| F1 D: PostgreSQL; 5, 8, 11, 13 | T10 | T08, T10 | T09 | T10 | R29 | T08, T10 |
| F1 S: приватне S3; 7–9, 13 | T05 | T07, T08 | T09 | T05, T10 | T07 | T10 |
| F1 W: worker; 8–12 | T10 | T08 | T09 | T10 | R10, R11 | T08 |
| F1 V: clamd; 10, 14 | T14 | T04, T14 | — | T04 | T04, R22 | T04, T14 |
| F1 L: append-only audit; 12 | T09 | T09 | T09 | T15 | T10, R29 | T10 |
| F1 K: recovery set; 13 | T10 | T10 | T09 | T10 | R19–R21 | T10 |
| F1 Z: registry / mirror; 14 | T14 | T14 | T14 | — | R22, T14 | T14 |
| F2 O: OWNER; 1, 3, 4, 8, 9, 13 | T03, T05 | T03 | T09, T12 | T12, T15 | T12 | T02 |
| F2 R: адресат; 4, 5, 7, 8 | T05 | T03 | T09 | T05, T13 | T12 | T02, T13 |
| F2 H: SECURITY_ADMIN; 12 | T03 | T11 | T11, T15 | T11, T15 | T11 | T11 |
| F2 A: API/BFF; 1–3, 5–7, 9–13 | T03, T05 | T06, T08 | T09, T11 | T02, T05, T15 | T12 | T02, T06, T11 |
| F2 D: PostgreSQL; 2, 6, 10, 12 | T10 | T06, T08 | T09, T11 | T10, T15 | R29 | T06, T11 |
| F2 S: private CLEAN object / storage edge; 8 | T05, T13 | T08, T13 | T12 | T05, T12, T13 | R17, T12 | T13 |
| F2 L: audit; 11, 13 | T09 | T09 | T09, T15 | T15 | R29 | T10, T15 |
| F2 Q: агрегати; 13 | T10 | T11 | T15 | T11, T15 | R31, R33 | T11, T15 |

Посилання R належать до [RMA workbook](./08-resiliency-model.md#3-rma-workbook). Після зміни DFD власник перевіряє кожну клітинку та додає сценарій, якщо з’явився новий актив або довірений виклик.

## 7. Межі гарантій та реагування

Для S3 строк signed URL перевіряється на початку запиту; завантаження, розпочате до expiry, може тривати після нього. Отже, 60 с у NFR-10 обмежують можливість почати новий GET, а не тривалість уже відкритого потоку. Вимога миттєво розірвати передачу потребувала б download proxy та зміни архітектури. [AWS: presigned URL expiration](https://docs.aws.amazon.com/AmazonS3/latest/userguide/using-presigned-url.html).

У разі витоку: відкликати сесії/гранти, обмежити видачу нових URL, ротувати скомпрометовані service credentials, зберегти audit evidence і перевірити охоплені об'єкти. Не видаляти журнали або байти для «приховування» інциденту. Модель зберігання evidence і строків наведена в [data model](./07-data-model.md), відповідальні та сповіщення — у [monitoring model](./12-monitoring-alerting-model.md).
