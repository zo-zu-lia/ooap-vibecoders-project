# Resiliency model — стійкість до відмов

[← До вступу та змісту](../FileFlow_SRS.md)

CID (*Component Interaction Diagram*) показує п’ять взаємодій. RMA workbook містить по три сценарії відмов для кожної взаємодії. Пріоритети й критерії приймання пов’язані з [SRS](../FileFlow_SRS.md), [обробкою помилок](./05-error-handling.md) та [конкурентними сценаріями](./06-concurrency-patterns.md).

## 1. Цілі та припущення

| Ціль | Значення | Як перевірити |
|---|---|---|
| Доступність API метаданих, NFR-01 | ≥99,5% за календарний місяць | Незалежний probe і помилки API; 0,5% бюджету — 216 хв для 30-денного місяця. |
| Відновлення після втрати VM, NFR-06 | RPO ≤24 год, RTO ≤8 год | Відновити БД **і байти** з recovery set на чистій VM. |
| Цілісність | Немає lost update, дубльованого ефекту або CLEAN без scan | Fault injection на межах транзакцій, worker lease і S3 operations. |
| Відкликання доступу, NFR-10 | Після commit немає нових URL; строк раніше виданих ≤60 с | Race ACL/download і перевірка expiry на фактичному сховищі. |

Одна VM є спільною точкою відмови. Restart policy скорочує простій процесу, але не забезпечує доступність при втраті хоста, диска чи регіону. Заявлені SLO — цілі, а не властивості, автоматично гарантовані Docker Compose.

## 2. CID — модель взаємодій

```mermaid
flowchart LR
    B["Браузер / SPA"]
    I["Корпоративний IdP"]
    A["API / BFF"]
    D[("PostgreSQL: metadata, jobs, audit")]
    S[("Private object storage")]
    W["Worker: SCAN"]
    V["ClamAV"]
    P["Worker: PURGE / CLEANUP"]
    B -->|"I1: login / callback"| A
    A <-->|"I1: code exchange / identity"| I
    A -->|"I1: session commit"| D
    B <-->|"I2: signed multipart PUT"| S
    B -->|"I3: complete / mutation"| A
    A <-->|"I3: TX, CAS, quota"| D
    A -->|"I3: complete multipart"| S
    D <-->|"I4: claim / fenced result"| W
    S -->|"I4: stream file"| W
    W <-->|"I4: INSTREAM / verdict"| V
    D <-->|"I5: CAS / purge state"| P
    P -->|"I5: delete / verify"| S
```

Кожний I-ID позначає бізнес-взаємодію з кількома технічними викликами. Scan і purge використовують той самий код worker із різними job kinds; окремі блоки потрібні для аналізу, а не для введення мікросервісів.

| ID | Взаємодія й результат | Протокол і тип | Параметри локальної конфігурації | Власник |
|---|---|---|---|---|
| I1 | SSO → серверна сесія | OIDC/HTTP і SQL, синхронно | Discovery/JWKS 5 с, token exchange 8 с, state TTL 5 хв. | Backend / Identity |
| I2 | PUT частин → manifest | Signed S3 PUT, синхронно для частини | До 4 PUT на файл; XHR 300 с, до 3 спроб частини. Кожна спроба отримує новий URL. | Frontend / Storage |
| I3 | Complete → committed version | REST, SQL та S3, синхронно з відновленням через job | PostgreSQL lock/statement timeout 10/15 с. S3 connect/read timeout 3/20 с. Reconciliation знаходить `COMPLETING` старші за 30 с. | Backend |
| I4 | Claim → checksum/AV → статус | PostgreSQL job, S3 stream, ClamAV INSTREAM, асинхронно для клієнта | Lease 120 с, renew кожні 20 с, до 3 спроб, AV socket timeout 60 с і налаштований scan time 600 с. | Worker |
| I5 | Retention → purge → квота | PostgreSQL job і S3 delete, асинхронно | Звіряння між задачами з інтервалом від 30 с. До 3 спроб, паузи 10 та 20 с. Задачі FAILED доступні security admin для retry. | Worker / Operations |

API і worker використовують окремі пули з межами 8 і 4 з’єднання. Окремі storage-операції complete і purge виконуються між короткими DB-транзакціями. Видача URL локально підписує його під ACL lock. Commit revoke впорядковується відносно рішення про видачу, а отримання мережевої відповіді клієнтом має власну затримку.

## 3. RMA workbook

Оцінка **P1** — загроза цілісності/доступу або повна недоступність, **P2** — деградація окремого потоку зі збереженням даних. Це пріоритет реагування на сценарій, не статистично виміряна ймовірність. Власник I1–I3 — backend, I4–I5 — worker/operations; черговий координує інциденти за [alerting model](./12-monitoring-alerting-model.md).

| RMA / I | Відмова | Наслідок і виявлення | Відновлення / mitigation | Інваріант і fault-injection перевірка |
|---|---|---|---|---|
| R01 / I1 | IdP не відповідає або повертає 5xx, P2 | Новий вхід недоступний; dependency timeout, сплеск login failures | Завершити запит за deadline, показати повторний login. Цільовий breaker: 5 технічних відмов за 30 с, пауза 30 с, один пробний запит; чинні сесії діють лише в межах своєї політики перевірки. | Немає локального обходу SSO. Заблокувати IdP мережею й перевірити відмову входу та поведінку наявної сесії. |
| R02 / I1 | Відповідь token exchange втрачена після використання code, P2 | BFF не знає результату, повтор дає invalid_grant | Відкинути незавершений auth flow; нові state/nonce/PKCE і новий вхід. Не повторювати старий code у циклі. | Одна підтверджена сесія або жодної. Обірвати з'єднання після споживання code. |
| R03 / I1 | PostgreSQL падає під час запису сесії, P1 | Cookie не відповідає збереженій сесії; DB error | Cookie видавати тільки після commit. За невідомого результату cookie не видавати; зайва сесія втратить чинність за TTL. Новий login після відновлення БД. | Неавторизований користувач не потрапляє в API. Убити DB connection до та після commit. |
| R04 / I2 | PUT частини обривається, P2 | Немає підтвердженого ETag, індикатор upload зупинився | Повторити той самий part number і ті самі байти, до 3 спроб із паузами 0,75 і 1,5 с у браузері. | Частина не дублюється в manifest. Обірвати передачу посередині частини. |
| R05 / I2 | Signed PUT URL прострочений, P2 | Storage повертає 403 expiry; це не JSON Problem від API | Запросити новий URL через API з повторною перевіркою сесії, ACL та upload TTL; повторити частину. Справжню відмову ACL не маскувати retry. | Прострочений upload не поновлюється непомітно. Зсунути час тестового URL та відкликати ACL перед перевидачею. |
| R06 / I2 | Storage повертає 503 або заповнений, P2 | Частини не приймаються, storage error і disk alert | Зменшити паралелізм, обмежити retry, призупинити нові upload. Після expiry виконати abort і звільнити резерв лише за підтвердженого cleanup. | Немає необмеженого зростання orphan-байтів. Емулювати 503 і ENOSPC у тестовому сховищі. |
| R07 / I3 | S3 complete успішний, DB commit не відбувся, P1 | Приватний об'єкт без committed-версії; pending operation у reconciler | API фіксує стан `COMPLETING` перед запитом до сховища. Повтором з тим самим ключем перевірити storage і БД, виконати CAS або передати orphan на cleanup. | Об'єкт не видимий без версії; не видалити об'єкт чинної complete-операції. Зупинити API після S3 success до DB commit. |
| R08 / I3 | Два complete з однаковим expectedVersionNo, P2 | Один commit, інший `409 VERSION_CONFLICT` | CAS і UNIQUE не дають загубити оновлення. Worker прибирає конфліктний об’єкт. Інтерфейс пропонує оновити відомості про файл перед повторною спробою. | Рівно один новий номер. Одночасно завершити дві сесії з бар'єром перед CAS. |
| R09 / I3 | Відповідь 202 загублена після commit, P2 | Клієнт повторює complete, але версія вже існує | Повтор із тим самим Idempotency-Key повертає збережений результат після перевірки прав. Унікальний результат на upload ID захищає і після TTL ключа. | Одна версія й одноразове списання квоти. Для успішного upload створюються окремі задачі `COMPLETE` для відновлення після збою та `SCAN` для перевірки. Повтор запиту не дублює жодну з них. Втратити HTTP-відповідь і повторити команду 10 разів. |
| R10 / I4 | Worker падає після claim, P2 | RUNNING із простроченим lease, росте вік черги | Після завершення lease за наявності спроб worker повторно бере задачу, збільшує `attempts` і створює новий `lease_token`. Коли спроби вичерпано, задача переходить у `FAILED`. Не втрачати pending job на restart. | Job залишається в БД. SIGKILL worker одразу після claim, перевірити повторне виконання. |
| R11 / I4 | AV недоступний або завис, P2 | Scan timeout, версія лишається PENDING_SCAN | Bounded retry із backoff, після 3 спроб FAILED і alert. Залишити попередню CLEAN-версію доступною; нову не позначати CLEAN чи malware-REJECTED через технічний timeout. | Fail closed. Зупинити AV, перевірити відсутність download для нової версії й ручний requeue після ремонту. |
| R12 / I4 | Старий worker повернув результат після повторного claim, P1 | Перевірка `lease_token` і строку дії під `FOR UPDATE` завершується `LeaseLost` до запису результату | Один TX перевіряє token і PENDING_SCAN, фіксує scan, DONE й унікальну audit-подію. Прострочений власник відкидає результат. | Одноразовий ефект без суперечливих статусів. Призупинити worker A, дати B закінчити, відновити A. |
| R13 / I5 | Purge конкурує з recover або встановленням hold, P1 | CAS одного учасника не проходить; `409` для програного recover/hold | Спільний file row lock. Hold до переходу блокує purge; після PURGING hold/recover не повертають успіх. | ACTIVE або held-файл не видаляється. Перевірити обидва порядки commit з одночасним запуском. |
| R14 / I5 | S3 delete виконався, але відповідь втрачена, P2 | Worker не впевнений у результаті; retry counter | Повторити delete конкретного object key/version ID, перевірити відсутність. Для versioned bucket прибрати фізичні версії, а не лише delete marker. | PURGED тільки після підтвердження всіх об'єктів. Втратити відповідь storage і повторити job. |
| R15 / I5 | Об'єкт видалений, worker впав до DB finalize, P1 | Файл лишається PURGING, quota ще зайнята | Повтор перевіряє відсутність, атомарно записує PURGED, зменшує used_bytes й додає audit за унікальним effect key. | Не відновлювати втрачений файл і не віднімати квоту двічі. SIGKILL між delete та finalize. |

### Ознаки ризику та зв’язок із перевірками

L — експертна ймовірність для однієї dev-VM: 1 низька, 2 середня, 3 висока. P1/P2 з workbook визначає порядок реагування. Посилання на тести описують існуюче покриття; для часткових випадків зазначено умову, яку ще потрібно відтворити. Загальні результати попереднього прогону наведено в [локальному звіті](../VERIFICATION.md).

| Відмова | L | Виявлення / alert | Поточне покриття та наступні перевірки |
|---|---:|---|---|
| R01 | 2 | A03, OIDC failure ratio | Є fail-closed тест refresh. Окрема перевірка доступності під час нового входу. |
| R02 | 1 | A03, невдала видача сесії після callback | Перевірити втрату відповіді token exchange у тестовому IdP. |
| R03 | 1 | A01, API readiness; A07, DB | Перевірити розрив з’єднання навколо commit сесії, звірити cookie. |
| R04 | 2 | Результат PUT і клієнтський статус | Перервати одну тестову передачу й звірити manifest. |
| R05 | 2 | Клієнтська 403 від storage | Є expiry/ACL тести окремих механізмів. Перевірити перевидачу саме PUT після expiry та revoke. |
| R06 | 2 | A06, bytes/inodes; стан upload | Є тести квоти, stale multipart cleanup та межі signed part. Перевірити реакцію на 503/ENOSPC. |
| R07 | 1 | A04, job kind COMPLETE | `test_complete_recovers_after_s3_success_before_database_commit`. |
| R08 | 2 | B11, `VERSION_CONFLICT` | Є API-перевірки version conflict і паралельного complete з різними ключами; окремий бар’єр двох сесій лишається сценарієм workbook. |
| R09 | 2 | Повтор 202 та один `file_versions.upload_id` | Є replay/parallel complete. Перевірити втрату HTTP-відповіді після commit. |
| R10 | 1 | A04, job age та lease | Є тест повторного claim у R12. Перевірити аварійне завершення реального worker після claim. |
| R11 | 2 | A03/A04, AV failure ratio і FAILED SCAN | `test_scanner_unavailable_keeps_pending_and_retries_safely`. |
| R12 | 1 | A04, `job_lease_lost`, стан версії | `test_reclaimed_lease_fences_old_scan_result_and_audit`. |
| R13 | 1 | Результат recover/hold, стан файла | `test_hold_recover_and_irreversible_purge_preserve_invariants`, `test_purge_transition_blocks_recover_and_new_hold`. |
| R14 | 1 | A04, повтор PURGE | Повтор відсутнього об’єкта охоплено в R15. Перевірити окремо втрату S3-відповіді. |
| R15 | 1 | A04, PURGING і резерв квоти | `test_purge_transition_blocks_recover_and_new_hold` перевіряє перерваний finalize і завершення повтором. |

Для кожного fault-injection прогону записують build SHA, середовище, RMA ID, час ін’єкції, request/job ID, фактичний результат, час відновлення, PASS/FAIL та посилання на захищені логи. [Worker fault tests](../../tests/test_worker_integration.py) · [Security invariants](../../tests/test_security_invariants.py).

## 4. Спільні механізми захисту

- API і worker мають окремі пули; один цикл worker обробляє одну задачу, а ClamAV має один scan thread. За переповнення диска чи черги operations призупиняє нові upload за A04/A06. Автоматичне пригальмовування за порогами залишається цільовим.
- Fencing перевіряє поточний lease token і його строк у транзакції запису результату. Reconciliation працює з відомими upload/file IDs і безпечно повторює незавершені операції.
- Start-up перевіряє міграції, PostgreSQL та storage. При SIGTERM worker припиняє брати jobs; після переривання незавершене завдання знову стає кандидатом після lease expiry.

## 5. Disaster recovery і межі SLO

Після налаштування таймера systemd FileFlow кожні 12 годин створює зашифровану резервну копію бази PostgreSQL, файлів і маніфесту з контрольними сумами. На час знімка скрипт зупиняє API та фоновий обробник, потім запускає їх і перевіряє готовність. Під час контрольного відновлення скрипт створює окрему базу й сховище, анулює відновлені сесії та звіряє посилання й контрольні суми. [Процедура](../LOCAL_DEVELOPMENT.md#backups-and-recovery-checks) · [Локальний звіт](../VERIFICATION.md#verification-on-2026-12-12).

Для аварії хоста recovery set, ключ і службову конфігурацію треба зберігати поза VM. Під час promotion operations звіряє підтверджені purge та revoke після дати snapshot, а security admin погоджує відкриття відновленого середовища. Незалежний журнал цих змін і вимірювання off-host RTO є наступними кроками.

| Етап контрольного відновлення | Бюджет часу |
|---|---|
| Виявлення, рішення про відновлення, нова VM | 1 год |
| Встановлення контейнерів і конфігурації | 1 год |
| Restore PostgreSQL та потрібних об'єктів | 4 год |
| Звіряння видалень/прав, smoke tests, відкриття доступу | 2 год |

Разом — цільові 8 год. Щомісячний restore drill має виміряти фактичний час на обсязі тестових даних; якщо копіювання байтів не вкладається, потрібні інша пропускна здатність або менший RTO-scope, погоджений у SRS. Backup лише PostgreSQL не виконує RPO для файлової системи.

## 6. Джерела та зв'язки

- [PostgreSQL: row locks і SKIP LOCKED](https://www.postgresql.org/docs/current/sql-select.html#SQL-FOR-UPDATE-SHARE) — механізм конкурентного claim.
- [Docker Compose: startup order і health checks](https://docs.docker.com/compose/how-tos/startup-order/) — порядок запуску не замінює обробку runtime-відмов.
- [Модель даних](./07-data-model.md) — retention, квота й атомарні переходи.
- [Deployment model](./10-deployment-model.md) — recovery sets та єдина точка відмови.
