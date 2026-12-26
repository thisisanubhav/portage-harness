import { useEffect, useMemo, useState } from 'react'

type Health = { status: string; version: string; provider: string }

type ExecutionSummary = {
  id: string
  task_id: string
  instruction: string
  status: string
  verified?: boolean | null
  success: boolean
  reason: string
  provider: string
  model: string
  mode: string
  input_tokens: number
  output_tokens: number
  duration_ms: number
  tier_counts: Record<string, number>
  created_at: string
  completed_at: string
}

type Step = {
  index: number
  action_kind: string
  action: any
  ok: boolean
  tier: string
  error: string
  parse_error: string
  observation_url: string
  observation_title: string
  reason_ms: number
  duration_ms: number
  input_tokens: number
  output_tokens: number
}

type ExecutionDetail = {
  verification: {
    passed: boolean
    duration_ms: number
    checks: { name: string; kind: string; ok: boolean; detail: string }[]
  } | null
  recovery: { step_index: number; kind: string; detail: string; recovered: boolean }[]
  execution: ExecutionSummary & {
    goals: string[]
    start_url: string
    summary: string
  }
  steps: Step[]
}

function fmtMs(ms: number) {
  if (ms < 1000) return `${ms}ms`
  return `${(ms / 1000).toFixed(1)}s`
}

function fmtRel(iso: string) {
  if (!iso) return '—'
  const t = new Date(/[Z+]|-\d\d:\d\d$/.test(iso) ? iso : iso + 'Z').getTime()
  const d = (Date.now() - t) / 1000
  if (d < 60) return `${Math.floor(d)}s ago`
  if (d < 3600) return `${Math.floor(d / 60)}m ago`
  if (d < 86400) return `${Math.floor(d / 3600)}h ago`
  return new Date(iso).toLocaleDateString()
}

function StatusBadge({ status, success }: { status: string; success: boolean }) {
  const color =
    status === 'completed' && success ? 'text-neutral-300 bg-neutral-900 border-neutral-700' :
    status === 'completed' ? 'text-amber-300 bg-amber-950 border-amber-900' :
    status === 'interrupted' ? 'text-sky-300 bg-sky-950 border-sky-900' :
    status === 'failed' ? 'text-rose-300 bg-rose-950 border-rose-900' :
    status === 'running' ? 'text-neutral-300 bg-neutral-800 border-neutral-700' :
    'text-neutral-400 bg-neutral-900 border-neutral-800'
  const label = success ? 'Agent done' : status
  return (
    <span className={`inline-flex items-center gap-1 text-[10px] font-medium uppercase tracking-wider px-1.5 py-0.5 border rounded mono ${color}`}>
      {label}
    </span>
  )
}

function ModeBadge({ mode }: { mode: string }) {
  const cls = mode === 'harness'
    ? 'text-emerald-300 bg-emerald-950/60 border-emerald-900'
    : 'text-neutral-400 bg-neutral-900 border-neutral-800'
  return <span className={`text-[10px] font-medium uppercase tracking-wider px-1.5 py-0.5 border rounded mono ${cls}`}>{mode}</span>
}

function TierBar({ counts }: { counts: Record<string, number> }) {
  const order = ['role+name', 'label', 'placeholder', 'text', 'css']
  const total = Object.values(counts).reduce((a, b) => a + b, 0)
  if (!total) return <span className="text-neutral-600 text-xs mono">—</span>
  return (
    <div className="flex h-1 w-28 overflow-hidden rounded bg-neutral-900" title={JSON.stringify(counts)}>
      {order.map((tier) => {
        const v = counts[tier] || 0
        if (!v) return null
        const w = (v / total) * 100
        const bg =
          tier === 'role+name' ? 'bg-emerald-500' :
          tier === 'label' ? 'bg-sky-500' :
          tier === 'placeholder' ? 'bg-indigo-500' :
          tier === 'text' ? 'bg-amber-500' :
          'bg-rose-500'
        return <div key={tier} className={bg} style={{ width: `${w}%` }} />
      })}
    </div>
  )
}

function App() {
  const [health, setHealth] = useState<Health | null>(null)
  const [executions, setExecutions] = useState<ExecutionSummary[] | null>(null)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [detail, setDetail] = useState<ExecutionDetail | null>(null)
  const [err, setErr] = useState<string | null>(null)

  async function refresh() {
    try {
      const [h, e] = await Promise.all([
        fetch('/api/health').then((r) => r.json()),
        fetch('/api/executions').then((r) => r.json()),
      ])
      setHealth(h)
      setExecutions(e.executions || [])
      setErr(null)
      setSelectedId(current => current ?? e.executions?.[0]?.id ?? null)
    } catch (e: any) {
      setErr(String(e))
    }
  }

  useEffect(() => {
    const initial = setTimeout(() => void refresh(), 0)
    const t = setInterval(() => void refresh(), 3000)
    return () => { clearTimeout(initial); clearInterval(t) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    if (!selectedId) return
    let cancelled = false
    void fetch(`/api/executions/${selectedId}`)
      .then((r) => r.ok ? r.json() : Promise.reject(r.statusText))
      .then((d) => { if (!cancelled) setDetail(d) })
      .catch(() => { if (!cancelled) setDetail(null) })
    return () => { cancelled = true }
  }, [selectedId, executions])

  const stats = useMemo(() => {
    if (!executions) return null
    const total = executions.length
    const byMode: Record<string, { n: number; done: number; tokens: number; ms: number }> = {}
    for (const e of executions) {
      const m = byMode[e.mode] ||= { n: 0, done: 0, tokens: 0, ms: 0 }
      m.n += 1
      if (e.success) m.done += 1
      m.tokens += (e.input_tokens || 0) + (e.output_tokens || 0)
      m.ms += e.duration_ms || 0
    }
    return { total, byMode }
  }, [executions])

  return (
    <div className="h-screen flex flex-col">
      <header className="border-b border-neutral-800 px-6 py-3 flex items-center justify-between">
        <div className="flex items-center gap-3">
          <div className="h-5 w-5 rounded-sm bg-gradient-to-br from-emerald-400 to-sky-400" aria-hidden />
          <span className="font-semibold tracking-tight">Portage</span>
          <span className="text-xs text-neutral-500 mono">reliability harness for browser agents</span>
        </div>
        <div className="text-xs mono text-neutral-400 flex items-center gap-4">
          {stats && (
            <>
              {Object.entries(stats.byMode).map(([m, s]) => (
                <span key={m} className="text-neutral-500">
                  {m} done <span className="text-neutral-300">{s.done}/{s.n}</span>
                </span>
              ))}
            </>
          )}
          {health ? (
            <span>v{health.version} · {health.provider} · <span className="text-emerald-400">{health.status}</span></span>
          ) : err ? (
            <span className="text-rose-400">api unreachable</span>
          ) : (
            <span>connecting…</span>
          )}
        </div>
      </header>

      <main className="flex-1 min-h-0 grid grid-cols-12 gap-0 overflow-hidden">
        {/* LEFT: execution list */}
        <aside className="col-span-4 border-r border-neutral-800 flex flex-col overflow-hidden">
          <div className="border-b border-neutral-800 px-4 py-2 text-xs uppercase tracking-wider text-neutral-500 flex items-center justify-between">
            <span>Executions</span>
            <span className="text-neutral-600">{executions?.length ?? '—'}</span>
          </div>
          <div className="flex-1 overflow-y-auto">
            {executions && executions.length === 0 && (
              <div className="p-4 text-xs text-neutral-500">
                No executions yet. Run the benchmarks:
                <pre className="mt-2 bg-neutral-900 p-2 rounded text-[10px] mono text-neutral-400 whitespace-pre-wrap">
PORTAGE_PROVIDER=scripted uv run python -m benchmarks.runner
                </pre>
              </div>
            )}
            {executions?.map((e) => {
              const sel = selectedId === e.id
              return (
                <button
                  key={e.id}
                  aria-pressed={sel}
                  onClick={() => { if (!sel) { setDetail(null); setSelectedId(e.id) } }}
                  className={`w-full text-left px-4 py-2.5 border-b border-neutral-900 transition
                    ${sel ? 'bg-neutral-900' : 'hover:bg-neutral-900/40'}`}
                >
                  <div className="flex flex-wrap items-center gap-2 mb-1">
                    <ModeBadge mode={e.mode} />
                    <StatusBadge status={e.status} success={e.success} />
                    {e.verified != null && (
                      <span className={`text-[11px] font-medium ${e.verified ? 'text-emerald-400' : 'text-rose-400'}`}>
                        {e.verified ? 'Verified' : 'Check failed'}
                      </span>
                    )}
                    <span className="text-[10px] text-neutral-500 mono ml-auto">{fmtRel(e.created_at)}</span>
                  </div>
                  <div className="text-sm text-neutral-200 truncate">{e.task_id}</div>
                  <div className="text-[11px] text-neutral-500 truncate mt-0.5">{e.instruction}</div>
                  <div className="text-[10px] text-neutral-500 mono mt-1 flex items-center gap-3">
                    <span>{fmtMs(e.duration_ms)}</span>
                    <span>{(e.input_tokens + e.output_tokens).toLocaleString()} tok</span>
                    <TierBar counts={e.tier_counts || {}} />
                  </div>
                </button>
              )
            })}
          </div>
        </aside>

        {/* RIGHT: detail */}
        <section className="col-span-8 flex flex-col overflow-y-auto">
          {!detail && (
            <div className="flex-1 flex items-center justify-center text-neutral-600 text-sm">
              {executions?.length ? 'Select an execution' : 'Run benchmarks to populate'}
            </div>
          )}
          {detail && (
            <>
              <div className="border-b border-neutral-800 px-6 py-3 flex items-start justify-between gap-6">
                <div className="min-w-0">
                  <div className="flex items-center gap-2 mb-1">
                    <ModeBadge mode={detail.execution.mode} />
                    <StatusBadge status={detail.execution.status} success={detail.execution.success} />
                    <span className="text-xs text-neutral-500 mono">{detail.execution.id}</span>
                  </div>
                  <h1 className="text-base font-medium tracking-tight truncate">{detail.execution.task_id}</h1>
                  <p className="text-xs text-neutral-400 mt-1">{detail.execution.instruction}</p>
                </div>
                <div className="text-right text-[11px] mono text-neutral-400 shrink-0 space-y-0.5">
                  <div>steps <span className="text-neutral-200">{detail.steps.length}</span></div>
                  <div>tokens <span className="text-neutral-200">{(detail.execution.input_tokens + detail.execution.output_tokens).toLocaleString()}</span></div>
                  <div>duration <span className="text-neutral-200">{fmtMs(detail.execution.duration_ms)}</span></div>
                  <div>reason <span className="text-neutral-200">{detail.execution.reason || '—'}</span></div>
                </div>
              </div>

              <Evidence detail={detail} />
              {detail.execution.goals.length > 0 && (
                <div className="border-b border-neutral-800 px-6 py-3">
                  <div className="text-[10px] uppercase tracking-wider text-neutral-500 mb-1.5">Plan</div>
                  <ol className="list-decimal list-inside text-xs text-neutral-300 space-y-0.5">
                    {detail.execution.goals.map((g, i) => <li key={i}>{g}</li>)}
                  </ol>
                </div>
              )}

              <div className="shrink-0 overflow-x-auto">
                <table className="w-full text-xs mono">
                  <thead className="sticky top-0 bg-neutral-950 border-b border-neutral-800">
                    <tr className="text-neutral-500">
                      <th className="text-left px-6 py-2 font-normal w-10">#</th>
                      <th className="text-left px-2 py-2 font-normal w-20">action</th>
                      <th className="text-left px-2 py-2 font-normal">target</th>
                      <th className="text-left px-2 py-2 font-normal w-20">tier</th>
                      <th className="text-right px-2 py-2 font-normal w-16">reason</th>
                      <th className="text-right px-2 py-2 font-normal w-16">step</th>
                      <th className="text-right px-6 py-2 font-normal w-16">tokens</th>
                    </tr>
                  </thead>
                  <tbody>
                    {detail.steps.map((s) => (
                      <tr key={s.index} className="border-b border-neutral-900 hover:bg-neutral-900/40">
                        <td className="px-6 py-1.5 text-neutral-500">{s.index}</td>
                        <td className="px-2 py-1.5">
                          <span className={s.ok ? 'text-neutral-200' : 'text-rose-400'}>{s.action_kind}</span>
                        </td>
                        <td className="px-2 py-1.5 text-neutral-400 break-words max-w-[280px]">
                          {targetLabel(s.action)}
                          {s.parse_error && <span className="text-rose-400"> · parse: {s.parse_error}</span>}
                          {s.error && <span className="text-rose-400" title={s.error}> · {s.error.slice(0, 100)}</span>}
                        </td>
                        <td className="px-2 py-1.5">
                          {s.tier && <TierPill tier={s.tier} />}
                        </td>
                        <td className="px-2 py-1.5 text-right text-neutral-500">{s.reason_ms}ms</td>
                        <td className="px-2 py-1.5 text-right text-neutral-500">{s.duration_ms}ms</td>
                        <td className="px-6 py-1.5 text-right text-neutral-500">{s.input_tokens + s.output_tokens}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </section>
      </main>
    </div>
  )
}

function Evidence({ detail }: { detail: ExecutionDetail }) {
  const { verification, recovery, execution } = detail
  const passed = verification?.checks.filter(c => c.ok).length
  return (
    <section aria-label="Verification" className="border-b border-neutral-800 px-6 py-4 space-y-3">
      <div className="flex items-center gap-3">
        <h2 className="text-sm font-medium">Verification</h2>
        {verification ? (
          <strong className={verification.passed ? 'text-emerald-400' : 'text-rose-400'}>
            {verification.passed ? 'Passed' : 'Failed'}
          </strong>
        ) : (
          <span className="text-xs text-neutral-400">
            {execution.mode === 'baseline' ? 'Not checked in baseline' : 'No checks recorded'}
          </span>
        )}
        {verification && <span className="ml-auto text-xs mono text-neutral-400">
          {passed} of {verification.checks.length} passed · {fmtMs(verification.duration_ms)}
        </span>}
      </div>
      {verification?.checks.map((check, i) => (
        <div key={i} className="flex gap-3 items-start text-xs">
          <span className={check.ok ? 'text-emerald-400' : 'text-rose-400'}>{check.ok ? 'PASS' : 'FAIL'}</span>
          <div className="min-w-0">
            <div className="font-medium">{check.name.replaceAll('-', ' ')} <span className="text-neutral-500 mono">{check.kind}</span></div>
            <p className="mt-1 text-neutral-400 whitespace-pre-wrap break-words">{check.detail}</p>
          </div>
        </div>
      ))}
      {recovery.length > 0 && (
        <div className="bg-sky-950/30 border-l-2 border-sky-500 pl-3 py-2 text-xs space-y-1">
          <h3 className="text-sky-300 font-medium">Recovery history</h3>
          {recovery.map((event, i) => (
            <p key={i} className="text-neutral-300 break-words">
              Step {event.step_index} · {event.kind} · {event.detail}
            </p>
          ))}
        </div>
      )}
    </section>
  )
}

function targetLabel(action: any): string {
  if (!action) return ''
  if (action.kind === 'navigate') return action.url || ''
  if (action.kind === 'done') return action.summary || ''
  if (action.target) {
    const { role, name, css } = action.target
    if (css) return `css ${css}`
    return `${role || ''} "${name || ''}"`
  }
  return ''
}

function TierPill({ tier }: { tier: string }) {
  const cls =
    tier === 'role+name' ? 'text-emerald-300 bg-emerald-950 border-emerald-900' :
    tier === 'label' ? 'text-sky-300 bg-sky-950 border-sky-900' :
    tier === 'placeholder' ? 'text-indigo-300 bg-indigo-950 border-indigo-900' :
    tier === 'text' ? 'text-amber-300 bg-amber-950 border-amber-900' :
    'text-rose-300 bg-rose-950 border-rose-900'
  return <span className={`text-[10px] px-1.5 py-0.5 border rounded ${cls}`}>{tier}</span>
}

export default App
