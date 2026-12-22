/**
 * abacus-credits-chip — Abacus.AI credit balance and per-request metrics in the Desktop status bar.
 *
 * Desktop half of the `abacus-credits-chip` agent package: the app copies this folder into
 * `$HERMES_HOME/desktop-plugins/abacus-credits-chip/` and loads it from there. One status-bar
 * component renders two chips:
 *
 *   1. BALANCE (this package's `GET /api/plugins/abacus-credits-chip/balance` → `computePointsLeft`
 *      through the user's Abacus provider plugin) — the remaining credits.
 *   2. METRICS (this package's `GET /api/plugins/abacus-credits-chip/metrics` →
 *      `{calls, credits, chat}`) — `N вызовов · за шаг X · в чате Y`: the user's CURRENT step
 *      (calls + summed `credits_used` since the step started) and the chat's running sum.
 *      The Python half emits `plugin.abacus-credits-chip.metrics` on every model call, so the
 *      chip follows the agent live; the step is zeroed when the next user request starts.
 *
 * REFRESH POLICY — live during a step (the plugin event), and the balance re-read once after
 * the request ends (10 s later, when Abacus has booked the charge):
 *   - `plugin.abacus-credits-chip.metrics` — per model call (metrics chip only);
 *   - `session.info` with `running: false` (the turn-end report) in ANY session;
 *   - `host.state.busyBySession` flipping to idle — a chat finished its step.
 * Safety nets: every 5 minutes, on window focus, and click (manual refresh).
 *
 * RENDERING — the portal shell paints every status-bar chip through one rule
 * (`portal-status-bar.css`: `[data-slot='portal-status-bar-chip'] > *`): mono signal face,
 * `--portal-type-micro-size` (12px), `--portal-weight-display`, `--portal-text-primary`, and the
 * chip fill. A plugin chip is that rule's direct child, so the plugin must NOT restate font, size
 * or colour: an inline style overrides the chip rule and the number ends up a different size and
 * ink than its neighbours. The wrappers below set layout only and let the chip rule paint.
 *
 * NOTE: runtime plugins may import ONLY `@hermes/plugin-sdk` and `react` — the loader rejects
 * anything else (`unsupported import`). Everything below goes through `host`.
 */
import { host, useValue, STATUSBAR_AREAS, useQuery, useQueryClient, Tip } from '@hermes/plugin-sdk'
import React from 'react'
import { jsx } from 'react/jsx-runtime'

const QUERY_KEY = ['abacus-credits-chip', 'balance']
const METRICS_KEY = ['abacus-credits-chip', 'metrics']
const REFRESH_MS = 5 * 60_000
// The balance is re-read once, 10 s after the turn ends: Abacus books the charge a moment after
// the reply, and the turn-end report itself arrives right after the final message.
const SETTLE_DELAYS = [10_000]

// Layout only. Font family/size/weight, ink and chip fill come from the shell's own chip rule
// (`portal-status-bar.css`), so this chip matches its neighbours by construction.
const CHIP_STYLE = {
  appearance: 'none',
  border: 'none',
  background: 'transparent',
  color: 'inherit',
  font: 'inherit',
  cursor: 'pointer',
  display: 'inline-flex',
  alignItems: 'center',
  gap: '0.25rem',
  height: '100%',
  padding: '0 0.375rem',
  borderRadius: 'var(--portal-radius-surface)',
  fontVariantNumeric: 'tabular-nums'
}

/** 30107 → "30 107" (thin spaces, ru thousands). A small balance keeps its cents. */
function fmt(value) {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    return null
  }
  if (Math.abs(value) >= 1000) {
    return Math.round(value)
      .toLocaleString('ru-RU')
      .replace(/\u00a0/g, '\u2009')
  }
  return value.toFixed(2)
}

/** 1.2 → "1.2", 19.45 → "19.4", 0 → "0". Credits are shown as the provider summed them. */
function fmtCredits(value) {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    return null
  }
  if (value === 0) {
    return '0'
  }
  const rounded = value < 0.1 ? value.toFixed(2) : value.toFixed(1)
  return rounded.replace(/\.0$/, '')
}

function balanceTooltip(data) {
  if (!data) {
    return 'Abacus.AI: остаток кредитов загружается…'
  }
  if (!data.ok) {
    return `Abacus.AI: остаток не прочитан — ${data.error ?? 'неизвестная ошибка'}`
  }
  const left = fmt(data.left) ?? '?'
  const monthly =
    typeof data.monthly === 'number' && data.monthly > 0 ? Math.round(data.monthly).toLocaleString('ru-RU') : null
  const pct = balancePercent(data)
  const lines = [
    `Остаток: ${left} кредитов` + (pct !== null ? ` (${pct}% от ${fmt(data.total) ?? '?'})` : ''),
    monthly ? `план: ${monthly} кредитов в месяц` : null
  ]
  return `Abacus.AI (RouteLLM) — ${lines.filter(Boolean).join(' · ')}. Обновляется после завершения запроса (в любом чате) и раз в 5 минут; клик — обновить сейчас.`
}

/** Share of the account's total credits still left: the server's `pct`, else round(left/total*100, 1). */
function balancePercent(data) {
  if (typeof data?.pct === 'number' && Number.isFinite(data.pct)) {
    return Math.round(data.pct * 10) / 10
  }
  const left = data?.left
  const total = data?.total
  if (typeof left !== 'number' || typeof total !== 'number' || !Number.isFinite(left) || !Number.isFinite(total) || total <= 0) {
    return null
  }
  return Math.round((left / total) * 1000) / 10
}

function metricsTooltip(data) {
  if (!data || !data.ok) {
    return 'Abacus.AI: статистика запроса загружается…'
  }
  const calls = Number(data.calls) || 0
  const credits = fmtCredits(Number(data.credits)) ?? '0'
  const chat = fmtCredits(Number(data.chat)) ?? '0'
  const total = data.total !== undefined && data.total !== null ? fmtCredits(Number(data.total)) ?? '0' : null
  return `За шаг: ${calls} вызовов модели, ${credits} кредитов · Всего в чате потрачено: ${chat} кредитов` +
    (total !== null ? ` · Всего за месяц: ${total} кредитов` : '')
}

/** A stack of coins, drawn inline so it never depends on an icon name the SDK may not export. */
function CoinIcon() {
  return jsx('svg', {
    'aria-hidden': 'true',
    width: 12,
    height: 12,
    viewBox: '0 0 16 16',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 1.4,
    strokeLinecap: 'round',
    strokeLinejoin: 'round',
    style: { flexShrink: 0 },
    children: [
      jsx('ellipse', { key: 'top', cx: 8, cy: 3.6, rx: 5.4, ry: 2.1 }),
      jsx('path', { key: 'b1', d: 'M2.6 3.6v3.2c0 1.16 2.42 2.1 5.4 2.1s5.4-.94 5.4-2.1V3.6' }),
      jsx('path', { key: 'b2', d: 'M2.6 6.8v3.2c0 1.16 2.42 2.1 5.4 2.1s5.4-.94 5.4-2.1V6.8' })
    ]
  })
}

/** A small pulse glyph for the per-request metrics chip. */
function PulseIcon() {
  return jsx('svg', {
    'aria-hidden': 'true',
    width: 12,
    height: 12,
    viewBox: '0 0 16 16',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 1.4,
    strokeLinecap: 'round',
    strokeLinejoin: 'round',
    style: { flexShrink: 0 },
    children: [jsx('path', { key: 'p', d: 'M1.5 8.5h2.6l1.6-4 2.2 7 1.7-4.6h4.9' })]
  })
}

function ChipButton({ icon, text, tip, fetching, onRefresh }) {
  return jsx(Tip, {
    label: tip,
    children: jsx('button', {
      type: 'button',
      onClick: onRefresh,
      style: { ...CHIP_STYLE, opacity: fetching ? 0.6 : 1 },
      children: [icon, jsx('span', { key: 't', children: text })]
    })
  })
}

function BalanceChip({ ctx, onRefresh }) {
  const query = useQuery({
    queryKey: QUERY_KEY,
    queryFn: () => ctx.rest('/balance'),
    refetchInterval: REFRESH_MS,
    refetchOnWindowFocus: true,
    staleTime: 5_000,
    retry: 1
  })
  const data = query.data
  const left = data?.ok ? fmt(data.left) : null
  const pct = data?.ok ? balancePercent(data) : null
  const failed = Boolean(data && !data.ok)
  return jsx(ChipButton, {
    icon: jsx(CoinIcon, { key: 'i' }),
    text: left === null ? (failed ? '?' : '…') : pct !== null ? `${left} (${pct}%)` : left,
    tip: balanceTooltip(data),
    fetching: query.isFetching,
    onRefresh
  })
}

function MetricsChip({ ctx, sessionId, onRefresh }) {
  const query = useQuery({
    queryKey: [...METRICS_KEY, sessionId ?? ''],
    queryFn: () =>
      ctx.rest(sessionId ? `/metrics?session_id=${encodeURIComponent(sessionId)}` : '/metrics'),
    refetchInterval: REFRESH_MS,
    refetchOnWindowFocus: true,
    staleTime: 5_000,
    retry: 1
  })
  const data = query.data
  const ok = Boolean(data && data.ok)
  const calls = ok ? Number(data.calls) || 0 : null
  const credits = ok ? fmtCredits(Number(data.credits)) : null
  const chat = ok ? fmtCredits(Number(data.chat)) : null
  const total = ok && data.total !== undefined && data.total !== null ? fmtCredits(Number(data.total)) : null
  const text = ok
    ? `${calls} вызовов · за шаг ${credits} · в чате ${chat}` + (total !== null ? ` · всего ${total}` : '')
    : '…'
  return jsx(ChipButton, {
    icon: jsx(PulseIcon, { key: 'i' }),
    text,
    tip: metricsTooltip(data),
    fetching: query.isFetching,
    onRefresh
  })
}

function AbacusStatusBar({ ctx }) {
  const client = useQueryClient()
  const busyBySession = useValue(host.state.busyBySession)
  const focusedSessionId = useValue(host.state.focusedSessionId)
  const prevBusy = React.useRef(busyBySession ?? {})
  const timers = React.useRef([])

  // One settled re-read burst per finished user request, debounced: several turn-end signals
  // can arrive for the same request.
  const scheduleRefresh = React.useCallback(() => {
    timers.current.forEach(clearTimeout)
    const invalidate = () => {
      client.invalidateQueries({ queryKey: QUERY_KEY })
      client.invalidateQueries({ queryKey: METRICS_KEY })
    }
    timers.current = SETTLE_DELAYS.map(delay => setTimeout(invalidate, delay))
  }, [client])

  React.useEffect(() => () => timers.current.forEach(clearTimeout), [])

  // Trigger 0: the plugin's own live metrics event — one per model call, emitted by the
  // Python half (`ctx.emit_to_session`). The metrics chip follows the agent while it works;
  // the balance chip still waits for the settled re-read after the request ends.
  React.useEffect(() => {
    const onMetrics = event => {
      const payload = event?.payload
      if (payload && typeof payload.calls === 'number') {
        client.setQueryData(
          [...METRICS_KEY, focusedSessionId ?? ''],
          { ok: true, calls: payload.calls, credits: payload.credits, chat: payload.chat, total: payload.total }
        )
      }
      client.invalidateQueries({ queryKey: METRICS_KEY })
    }
    return host.onEvent('plugin.abacus-credits-chip.metrics', onMetrics)
  }, [client, focusedSessionId])

  // Trigger 1: the gateway stream — a turn ending in ANY session (`running: false`).
  React.useEffect(() => {
    const onInfo = event => {
      const payload = event?.payload
      // A running=false frame is the turn-end report; a running=true frame is a heartbeat.
      if (payload && payload.running === false) {
        scheduleRefresh()
      }
    }
    return host.onEvent('session.info', onInfo)
  }, [scheduleRefresh])

  // Trigger 2: any chat finishes its step (busy → idle), focused or in a background tile/window.
  React.useEffect(() => {
    const now = busyBySession ?? {}
    const before = prevBusy.current ?? {}
    prevBusy.current = now
    const finished = Object.keys(before).some(id => before[id] && !now[id])
    if (finished) {
      scheduleRefresh()
    }
  }, [busyBySession, scheduleRefresh])

  const refresh = () => {
    client.invalidateQueries({ queryKey: QUERY_KEY })
    client.invalidateQueries({ queryKey: METRICS_KEY })
  }

  return jsx('span', {
    style: { display: 'inline-flex', alignItems: 'center', height: '100%' },
    children: [
      jsx(MetricsChip, { key: 'm', ctx, sessionId: focusedSessionId, onRefresh: refresh }),
      jsx(BalanceChip, { key: 'b', ctx, onRefresh: refresh })
    ]
  })
}

export default {
  id: 'abacus-credits-chip',
  name: 'Abacus Credits',
  version: '1.7.1',
  register(ctx) {
    ctx.register({
      id: 'abacus-credits-chip:statusbar',
      area: STATUSBAR_AREAS.right,
      render: () => jsx(AbacusStatusBar, { ctx })
    })
  }
}
