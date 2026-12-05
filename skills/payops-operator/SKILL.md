---
name: payops-operator
description: Автономный разбор возвратов (ФЗ-193, E-commerce, SaaS), контроль чеков 54-ФЗ, Smart Revenue Recovery (автоплатежи и ссылки) и утренний AI-CFO бриф через MCP ЮKassa с Policy Firewall.
---

# Скилл: Операционист ЮKassa (PayOps Guardian)

## Сценарий 1: Обращение покупателя на возврат
1. Пропусти сырой текст покупателя через карантинный разбор (`payops_process_ticket`) — без прямого вызова денежных инструментов.
2. Проверь реальный платёж (`get_payment`) и прошлые возвраты (`get_refunds`).
3. Рассчитай сумму по пресету тенанта (`events_fz193`: 100% ≥10 дн., 50% 5–9 дн., 30% 3–4 дн., 0% <3 дн.; `ecommerce_14d`; `saas_dunning`).
4. Собери валидный объект `receipt` возврата по 54-ФЗ и пропусти через Policy Firewall.
5. Если вердикт `NEED_APPROVAL` — покажи владельцу карточку с расчётом, флагом риска и `SHA-256` хэшем.

## Сценарий 2: Утренний AI-CFO бриф и 54-ФЗ Compliance Guard
1. Вызови `payops_cfo_audit` (под капотом: `get_payments`, `get_refunds`, `get_receipts`).
2. Выдели: чистую выручку, просадки конверсии по СБП/картам, чеки со статусом `canceled` (штрафной риск ФНС 75–100%) и кандидатов на Smart Dunning.

## Сценарий 3: Smart Revenue Recovery (Dunning)
1. Для отменённых платежей с `insufficient_funds` и сохранённым `payment_method_id` — запусти `payops_autopayment_retry` (автоплатёж + чек 54-ФЗ).
2. Для `expired_card` — сформируй ссылку на оплату с `save_payment_method: "optional"` или счёт `create_invoice`.
