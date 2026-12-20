# abacus-credits-chip

Abacus.AI (RouteLLM) credit balance and per-request metrics for the **Hermes Desktop** status bar.

Две плашки в статус-баре Hermes Desktop:

- **Остаток кредитов** — `19 742 · 33.3%` (процент от `totalComputePoints`), тултип: остаток, процент, месячный план.
  Обновляется после завершения хода (через 10 с), раз в 5 минут, по клику и при фокусе окна.
- **Метрики запроса** — `N вызовов · за шаг X · в чате Y`: число вызовов модели за последний запрос
  пользователя, сумма `credits_used` за него и сумма за весь чат. Считается по `credits_used`
  из ответа провайдера; данные хранятся в `plugin-data/abacus-credits-chip/metrics.json`
  (переживают перезапуск).

## Требования

- Hermes Agent с **провайдером Abacus.AI RouteLLM** (плагин `plugins/model-providers/abacus`
  или старый `plugins/model-providers/custom/abacus.py`), ключ в `HERMES_CUSTOM_ROUTELLM_ABACUS_AI_API_KEY`.
- Hermes Desktop (для плашек статус-бара; агентская часть работает и без него).

## Установка

Из git-репозитория:

```bash
hermes plugins install https://github.com/<you>/hermes-abacus-credits-chip --enable
```

Или вручную: положить папку в `~/.hermes/plugins/abacus-credits-chip` и включить:

```yaml
# config.yaml
plugins:
  enabled:
    - abacus-credits-chip
```

Desktop-половина (`desktop/plugin.js`) копируется приложением в `~/.hermes/desktop-plugins/abacus-credits-chip/`
автоматически при сканировании (Capabilities → Plugins → Rescan) или перезапуске.

## Как это работает

- `__init__.py` — хуки `post_api_request` (счёт вызовов и сумма `credits_used`) и `post_llm_call`
  (фиксация итога хода). Обёртка `_install_usage_bridge()` добавляет `credits_used`/`compute_points_used`
  в payload хука: ядро Hermes их не прокидывает, а обновление ядра обёртку не затирает.
- `dashboard/plugin_api.py` — `GET /api/plugins/abacus-credits-chip/balance` и `…/metrics?session_id=…`.
  Баланс читается через провайдер-плагин Abacus (`credit_balance()` → `computePointsLeft`),
  плагин не хранит ключей и не ходит в Abacus сам.
- `desktop/plugin.js` — две плашки статус-бара (только `@hermes/plugin-sdk`, `react`).

## Ограничение

Агентская часть использует внутренний метод ядра `ApiRequestHooksMixin._usage_summary_for_api_request_hook`
(обёртка в памяти при загрузке плагина), поэтому `hermes plugins validate` помечает его как
`no core override`. Плагин не предназначен для каталога Hermes в таком виде; для установки из
git-URL это не мешает.

## Лицензия

MIT
