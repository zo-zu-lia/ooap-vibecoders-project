# FileFlow

**FileFlow** — вебзастосунок для зберігання робочих документів і обміну ними всередині компанії. Працівники входять через корпоративний обліковий запис, знаходять файли за назвою та працюють із ними у просторах своїх команд.

- **Версії файлів.** Кожна заміна створює нову версію. Поки FileFlow перевіряє її контрольну суму та сканує вміст, попередня перевірена версія залишається доступною.
- **Обмін з колегами.** Власник простору може надати працівнику право перегляду чи редагування або створити тимчасове посилання для конкретного одержувача.
- **Відновлення й аудит.** Користувачі з відповідними правами можуть повернути файл із кошика або відновити попередню версію. Адміністратор безпеки налаштовує квоти й строки зберігання, блокує остаточне видалення та переглядає журнал дій.

## Локальний запуск

```sh
./scripts/start.sh
```

Відкрийте **http://localhost:8080** і ввійдіть за допомогою тестових облікових даних із `.local/credentials.txt`.
Для одночасної демонстрації ролей використовуйте різні акаунти. [Повторний вхід через Dex](./docs/LOCAL_DEVELOPMENT.md#session-revalidation) замінює попередній refresh token того самого користувача.

Docker Compose запускає API, worker, PostgreSQL, приватне S3-сховище, ClamAV, Dex OIDC та reverse proxy з лімітами пам'яті.

[Local development guide](./docs/LOCAL_DEVELOPMENT.md) описує запуск, ролі, тести, резервне копіювання, відновлення й моніторинг.

## Документація

Презентація FileFlow — [PDF](./docs/FileFlow.pdf) · [PowerPoint із нотатками доповідача](./docs/FileFlow.pptx).

[Специфікація FileFlow](./docs/FileFlow_SRS.md) описує можливості продукту, архітектуру та критерії приймання.

| Розділ | Документ | Зміст |
|---|---|---|
| 3 | [Опис продукту](./docs/FileFlow_SRS/03-product-description.md) | Актори, сценарії використання, функціональні й нефункціональні вимоги, Identity Management, модель даних та UML |
| 4 | [Архітектура](./docs/FileFlow_SRS/04-architecture.md) | SPA, модульний моноліт, фонові worker-и, PostgreSQL, S3-сумісне сховище та життєвий цикл файла |
| 5 | [Error Handling Design](./docs/FileFlow_SRS/05-error-handling.md) | REST API, контракти відповідей, коди помилок та стратегії обробки |
| 6 | [Concurrency Patterns Usage](./docs/FileFlow_SRS/06-concurrency-patterns.md) | П’ять сценаріїв конкурентного виконання, діаграми послідовності та гарантії коректності |

[OpenAPI-контракт](./docs/FileFlow_OpenAPI.yaml) описує 35 REST-операцій у форматі OpenAPI 3.0.3.

## Моделі даних, безпеки та експлуатації

| Документ | Зміст |
|---|---|
| [Data model](./docs/FileFlow_SRS/07-data-model.md) | 16 основних сутностей, ER-діаграми, класифікація й retention, consensus, batching, streaming, consistency |
| [Resiliency model](./docs/FileFlow_SRS/08-resiliency-model.md) | CID з 11 взаємодіями, RMA з 33 сценаріями відмов, кількісне ранжування та перевірки відновлення |
| [Security model](./docs/FileFlow_SRS/09-security-model.md) | 2 потоки, STRIDE за елементами DFD, 15 загроз із планом заходів та оцінкою ризику до і після контролів |
| [Deployment model](./docs/FileFlow_SRS/10-deployment-model.md) | Локальний Compose, проєкт розгортання на AWS Lightsail, кошторис, резервування та перехід до Multi-AZ |
| [Analytics model](./docs/FileFlow_SRS/11-analytics-model.md) | 15 продуктових метрик, зокрема WAU, MAU й повернення наступного тижня, дві воронки та фільтри за роллю, розміром і TTL |
| [Monitoring & alerting model](./docs/FileFlow_SRS/12-monitoring-alerting-model.md) | 19 метрик у моделі, 14 типів сповіщень, TLS лише з HTTPS, [опційний webhook](./docs/LOCAL_DEVELOPMENT.md#optional-alert-webhook) та 3 інструкції реагування |
