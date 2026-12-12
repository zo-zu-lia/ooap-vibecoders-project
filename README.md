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
Docker Compose запускає API, worker, PostgreSQL, приватне S3-сховище, ClamAV, Dex OIDC та reverse proxy з лімітами пам'яті.

[Local development guide](./docs/LOCAL_DEVELOPMENT.md) описує запуск, ролі, тести, резервне копіювання, відновлення й моніторинг.

## Документація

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
| [Resiliency model](./docs/FileFlow_SRS/08-resiliency-model.md) | CID із 5 взаємодіями, RMA workbook із 15 сценаріями відмов, recovery та fault injection |
| [Security model](./docs/FileFlow_SRS/09-security-model.md) | 2 потоки з межами довіри, STRIDE, 10 загроз із mitigation plan |
| [Deployment model](./docs/FileFlow_SRS/10-deployment-model.md) | Інфраструктурні діаграми локального Compose і цільової VM, ресурси, мережа, release/rollback і backup |
| [Analytics model](./docs/FileFlow_SRS/11-analytics-model.md) | 12 функціональних метрик із FR-зв'язками та 2 воронки |
| [Monitoring & alerting model](./docs/FileFlow_SRS/12-monitoring-alerting-model.md) | 15 операційних метрик, 10 alert rules, пороги, відповідальні й mitigation |
