# Операционист ЮKassa · PayOps Guardian

**Трек 2 · Интегратор — Хакатон «Агентизация платежей с MCP ЮKassa» (5–6 декабря 2026)**

- **Живой HTTPS-стенд:** [https://payops.harnessly.ru](https://payops.harnessly.ru)
- **Живой Telegram-бот клиента (поддержка):** [@payops_client_bot](https://t.me/payops_client_bot) — напишите обращение или попробуйте prompt-инъекцию как покупатель
- **Живой Telegram-бот владельца (1-клик админ):** [@payops_yookassa_bot](https://t.me/payops_yookassa_bot) — сюда мгновенно прилетают карточки на 1 клик, утренний CFO-бриф 09:00 и живые платежи/счета на `ShopID 1548729` (после вашего клика чек 54-ФЗ сразу возвращается клиенту в `@payops_client_bot` и обновляется веб-панель!)
- **Live MCP-интеграция:** `https://mcp.yookassa.ru/hackathon` (все 9 инструментов, тестовый магазин `ShopID 1548729` + мультитенантный демо-профиль `FitClub Pro`)

> *«Идеальный личный кабинет мерчанта ЮKassa — тот, в который владельцу бизнеса вообще не нужно заходить.»*

**PayOps Guardian** — мультитенантный ИИ-агент финансовых операций и **детерминированный Policy Firewall** поверх всех **9 инструментов** расширенного хакатонного MCP-сервера ЮKassa (`https://mcp.yookassa.ru/hackathon`). Построен в dual-mode формате:
1. **Нативное приложение Harnessly (`yookassa.payops`)** — установка из каталога за 60 секунд, нативный Сейф секретов, Smart Notices для 1-клик одобрений, Рутины для утреннего CFO-брифа, панель View (`ui/`), агентные `evals/*.json`.
2. **Standalone Web / Docker сервис** — запуск одной командой `docker compose up --build` без внешних зависимостей, с полным веб-интерфейсом, Live MCP Inspector и Streamable HTTP MCP-прокси (`POST /mcp`).

---

## Архитектура и 3 слоя защиты

```mermaid
flowchart LR
    subgraph Input["1. Вход и онбординг"]
        CH["Почта / Поддержка / Telegram"]
        CRON["Рутина 09:00 (CFO-бриф · 54-ФЗ · Dunning)"]
        ONB["Zero-Code Onboarding (60с · 2+ клиента)"]
    end

    subgraph Agent["2. ИИ-ядро (yookassa.payops)"]
        Q["Карантинный парсер\n0 тулов · taint=untrusted"]
        ORCH["PayOps Orchestrator\nФЗ-193 · E-com 14d · SaaS"]
    end

    subgraph FW["3. Policy Firewall & Vault (НЕ LLM)"]
        POL["Policy Engine\nостаток · лимит · 54-ФЗ · idempotency"]
        HITL["1-клик Approval Queue\nSHA-256 подпись параметров"]
        VAULT["AES-256-GCM Vault\nAAD=tenant_id (токен скрыт от LLM)"]
        LEDGER["Immutable Audit Ledger\n+ SSE Live MCP Inspector"]
    end

    MCP["MCP ЮKassa /hackathon\nВсе 9 инструментов"]

    CH --> Q --> ORCH
    CRON & ONB --> ORCH
    ORCH --> POL
    POL -->|AUTO_ALLOW| VAULT
    POL -->|NEED_APPROVAL / Prompt Injection| HITL -->|verify SHA-256| VAULT
    VAULT -->|Bearer Token| MCP --> LEDGER
```

### Почему бизнес может доверять этому агенту
- **Карантинный парсер без тулов (Уровень 1):** сырое сообщение покупателя никогда не попадает в модель с доступом к денежным инструментам (`taint=untrusted`).
- **Детерминированный Policy Firewall (Уровень 3):** LLM не может провести возврат сама в обход кода. Жёсткий Python-движок проверяет:
  - реальный статус платежа (`succeeded`) и доступный остаток `payment.amount - sum(prior_refunds)` через MCP;
  - лимит одной авто-операции и дневной авто-бюджет тенанта;
  - **защиту от Prompt Injection** — при обнаружении манипуляции или завышенной суммы авто-выполнение жёстко блокируется (`NEED_APPROVAL`, `risk=critical`);
  - **54-ФЗ Pre-flight Validator** — проверяет все обязательные теги чека (`customer`, `items`, `vat_code`, `measure="piece"`, `payment_subject`, `payment_mode`, `internet=true`, `tax_system_code`) и совпадение итоговой суммы до отправки в MCP;
  - **SHA-256 Approval Lock** — при 1-клик одобрении владельца хэш параметров пересчитывается и проверяется `hmac.compare_digest` (подмена на 1 копейку даёт `409 Conflict`);
  - **Idempotency Guard + Immutable Audit Ledger** — исключает двойные возвраты/списания.
- **Zero-Exposure Token Vault (`AES-256-GCM`):** MCP-токен каждого клиента шифруется с привязкой к `tenant_id` (AAD), никогда не отдаётся в API и никогда не попадает в промпт LLM.

---

## Все 9 инструментов MCP ЮKassa (`/hackathon`)

| # | Инструмент | Роль в PayOps Guardian |
|---|---|---|
| 1 | `create_payment` | Платежи с чеком 54-ФЗ, `save_payment_method` (`required`/`optional`), **Smart Dunning автоплатежи** по `payment_method_id` |
| 2 | `get_payment` | Верификация реального платежа и чтение сохранённого `payment_method_id` |
| 3 | `get_payments` | Утренний AI-CFO бриф, конверсия по СБП/картам, поиск `canceled`-платежей для Revenue Recovery |
| 4 | `create_invoice` | Выставление детализированных счетов с корзиной и чеком 54-ФЗ (доплаты, апгрейды, B2B) |
| 5 | `get_invoice` | Проверка статуса оплаты счёта и связанного платежа |
| 6 | `create_refund` | Полные и частичные возвраты по правилам бизнеса с атомарным чеком возврата 54-ФЗ |
| 7 | `get_refunds` | Расчёт доступного остатка платежа перед новым возвратом (защита от переплаты) |
| 8 | `get_refund` | Трекинг финализации возврата |
| 9 | `get_receipts` | **54-ФЗ Compliance Guard**: аудит статусов (`pending`/`succeeded`/`canceled`) и фискальных реквизитов |

---

## Быстрый старт (Docker — 1 команда)

```bash
cp .env.example .env
# Укажите свой YOOKASSA_DEFAULT_MCP_TOKEN (и опционально LLM_BASE_URL / LLM_API_KEY) в .env
docker compose up --build
```

Откройте **http://localhost:8080** — доступен весь интерфейс, Live MCP Inspector и Streamable HTTP MCP-сервер на `POST http://localhost:8080/mcp`.

### Локальный запуск для разработки

```bash
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt
npm install && npm run build

# Запуск тестов (18 unit + E2E тестов)
PYTHONPATH=backend .venv/bin/pytest -v backend/tests

# Запуск сервера
PYTHONPATH=backend .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8080
```

### Подключение как Harnessly App (`yookassa.payops`)

```bash
harnessly app validate . --strict
harnessly app dev .
harnessly app enable yookassa.payops
```

---

## Подключение второго клиента без изменения кода (Трек 2)

1. В шапке интерфейса преднастроены **2 независимых профиля**:
   - **Afisha Events · Билеты (LIVE ЮKassa)** — пресет `events_fz193` (шкала ФЗ-193: 100%/50%/30%/0%), подключён к живому тестовому магазину.
   - **FitClub Pro · SaaS Подписки (Профиль #2)** — пресет `saas_dunning` (период охлаждения + Smart Revenue Recovery + аудит отклонённых чеков).
2. Нажмите **«+ Подключить за 60с»** в правом верхнем углу (или `POST /api/tenants`), введите `ShopID`, `MCP-токен`, выберите отраслевой пресет (`events_fz193` / `ecommerce_14d` / `saas_dunning`) и лимит автономии — новый магазин изолированно запускается без перезапуска сервиса и без строчки кода.

---

## Окупаемость (ROI)

- **Smart Revenue Recovery:** возврат 15–25% неуспешных/рекуррентных платежей через автоплатежи и авто-ссылки. При обороте 3 млн ₽/мес и доле отказов 8% (240 000 ₽) → **+36 000–60 000 ₽ спасённой выручки ежемесячно**.
- **Ускорение возвратов в 10×:** с 12 минут до < 60 секунд (~35 часов и 50–70 тыс. ₽ экономии/мес на 200 обращениях).
- **Снятие риска штрафов 54-ФЗ:** pre-flight валидация и мониторинг `canceled`-чеков защищают от штрафов ФНС (75–100% суммы расчёта).
