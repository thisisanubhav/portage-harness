import { useEffect, useMemo, useState } from 'react'

type Health = { status: string; version: string; provider: string }
type Filter = 'all' | 'harness' | 'baseline' | 'attention' | 'awaiting'

type Approval = {
  id: number
  execution_id: string
  step_index: number
  kind: string
  action_kind: string
  action: any
  target_label: string
  reason: string
  url: string
  snapshot: string
  status: string
  decided_by: string
  note: string
  created_at: string
  decided_at: string
}

type ExecutionSummary = {
  id: string
  task_id: string
  instruction: string
  status: string
  verified?: boolean | null
  verifier_ran?: boolean
  verifier_inconclusive?: boolean
  awaiting?: Approval | null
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
  approvals: Approval[]
  awaiting?: Approval | null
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
  if (!iso) return ''
  const t = new Date(/[Z+]|-\d\d:\d\d$/.test(iso) ? iso : iso + 'Z').getTime()
  const d = (Date.now() - t) / 1000
  if (d < 60) return `${Math.floor(d)}s ago`
  if (d < 3600) return `${Math.floor(d / 60)}m ago`
  if (d < 86400) return `${Math.floor(d / 3600)}h ago`
  return new Date(iso).toLocaleDateString()
}

function displayTask(id: string) {
  return id.replace(/^t\d+_/, '').replaceAll('_', ' ')
}

function StatusBadge({ status, success, reason }: { status: string; success: boolean; reason?: string }) {
  // A human-accepted completion succeeded on a person's judgement, not a
  // machine-checked pass — give it its own label so it never reads as verified.
  const humanOk = success && reason === 'human_accepted'
  const color =
    humanOk ? 'text-violet-700 bg-violet-50 border-violet-200' :
    status === 'completed' && success ? 'text-stone-700 bg-stone-100 border-stone-300' :
    status === 'completed' ? 'text-amber-800 bg-amber-50 border-amber-200' :
    status === 'awaiting_approval' ? 'text-violet-700 bg-violet-50 border-violet-200' :
    status === 'interrupted' ? 'text-sky-700 bg-sky-50 border-sky-200' :
    status === 'failed' ? 'text-rose-700 bg-rose-50 border-rose-200' :
    status === 'running' ? 'text-stone-700 bg-stone-100 border-stone-300' :
    'text-stone-600 bg-stone-50 border-stone-200'
  const label = humanOk ? 'You accepted' : success ? 'Agent done' : status === 'awaiting_approval' ? 'Awaiting you' : status
  return (
    <span className={`inline-flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider px-2 py-0.5 border rounded-full mono ${color}`}>
      {label}
    </span>
  )
}

function ModeBadge({ mode }: { mode: string }) {
  const cls = mode === 'harness'
    ? 'text-emerald-800 bg-emerald-50 border-emerald-200'
    : 'text-stone-600 bg-stone-50 border-stone-200'
  return <span className={`text-[10px] font-semibold uppercase tracking-wider px-2 py-0.5 border rounded-full mono ${cls}`}>{mode}</span>
}

function TierBar({ counts }: { counts: Record<string, number> }) {
  const order = ['role+name', 'label', 'placeholder', 'text', 'css', 'vision']
  const total = Object.values(counts).reduce((a, b) => a + b, 0)
  if (!total) return <span className="text-stone-400 text-xs mono">no targets</span>
  return (
    <div className="flex h-1.5 w-28 overflow-hidden rounded-full bg-stone-200" title={JSON.stringify(counts)}>
      {order.map((tier) => {
        const v = counts[tier] || 0
        if (!v) return null
        const w = (v / total) * 100
        const bg =
          tier === 'role+name' ? 'bg-emerald-600' :
          tier === 'label' ? 'bg-sky-600' :
          tier === 'placeholder' ? 'bg-indigo-600' :
          tier === 'text' ? 'bg-amber-600' :
          tier === 'vision' ? 'bg-fuchsia-600' :
          'bg-rose-600'
        return <div key={tier} className={bg} style={{ width: `${w}%` }} />
      })}
    </div>
  )
}

/* Verification outcome palette.
   Validated with the dataviz validator against the cream surface (#f6efe3):
   teal #0d9488 vs rose #9f1239 — CVD ΔE 14.8 deutan, normal 31.1, contrast >= 3:1,
   every check PASS. "Not checked" is a deliberate context gray carrying a hatch:
   baseline never runs the verifier, and the one rule this dashboard must never
   break is reading "nobody looked" as "it failed". */
const OUTCOME = {
  passed: { label: 'Checks passed', color: '#0d9488' },
  disagreed: { label: 'Checks disagreed', color: '#9f1239' },
  /* Checks ran and could not be evaluated (a stale read, a failed verifier page
     load). Blue, not amber: this is "we don't know", not a warning. Validated
     with the palette script against the cream surface — it leaves the limiting
     pair untouched (teal/rose, CVD ΔE 14.8, normal 31.1) and clears every
     check itself. Amber failed the normal-vision floor against rose at 14.1. */
  inconclusive: { label: 'Checks inconclusive', color: '#1d4ed8' },
  unchecked: { label: 'Not checked', color: '#b9b2a7' },
} as const

type Outcomes = {
  passed: number; disagreed: number; inconclusive: number; unchecked: number; total: number
}

function tally(rows: ExecutionSummary[]): Outcomes {
  const t = { passed: 0, disagreed: 0, inconclusive: 0, unchecked: 0, total: rows.length }
  for (const r of rows) {
    // Gate on verifier_ran BEFORE reading verified: a record with no checks
    // reports verified=false, and that is "nobody looked", not "it failed".
    if (!r.verifier_ran) t.unchecked++
    else if (r.verified === true) t.passed++
    // Then gate on inconclusive, which ALSO reports verified=false but means
    // "we looked and could not tell". Counting it as disagreement would blame
    // the agent for a read the harness could not resolve.
    else if (r.verifier_inconclusive) t.inconclusive++
    else t.disagreed++
  }
  return t
}

/* One segmented bar. Segments carry a 2px surface gap, 4px rounded ends, a hover
   tooltip, and direct labels below — the relief the validator requires for the
   low-contrast context gray, and the secondary encoding that keeps identity off
   colour alone. */
function OutcomeBar({ t, showLegend = false }: { t: Outcomes; showLegend?: boolean }) {
  const keys = ['passed', 'disagreed', 'unchecked'] as const
  if (!t.total) return <div className="bar-track bar-empty" />
  return (
    <>
      <div className="bar-track">
        {keys.map((k) => {
          const v = t[k]
          if (!v) return null
          const pct = (v / t.total) * 100
          return (
            <span
              key={k}
              className={`bar-seg${k === 'unchecked' ? ' bar-seg-hatch' : ''}`}
              style={{ width: `${pct}%`, background: OUTCOME[k].color }}
              title={`${OUTCOME[k].label}: ${v} of ${t.total} (${Math.round(pct)}%)`}
            />
          )
        })}
      </div>
      {showLegend && (
        <div className="bar-legend">
          {keys.map((k) => (
            <span key={k} className="bar-legend-item">
              <i className={k === 'unchecked' ? 'swatch swatch-hatch' : 'swatch'} style={{ background: OUTCOME[k].color }} />
              {OUTCOME[k].label}
              <b>{t[k]}</b>
            </span>
          ))}
        </div>
      )}
    </>
  )
}

/* The story the raw counts don't tell: an agent's "done" is a claim, the checks
   are the independent answer, and only the harness arm actually looks. */
function InsightPanel({ executions }: { executions: ExecutionSummary[] }) {
  const all = tally(executions)
  const harness = tally(executions.filter(e => e.mode === 'harness'))
  const baseline = tally(executions.filter(e => e.mode === 'baseline'))
  // The headline: the agent reported success AND the checks disagreed.
  const caught = executions.filter(
    e => e.success && e.verifier_ran && e.verified === false && !e.verifier_inconclusive,
  ).length

  return (
    <div className="insight-row">
      <section className="insight-card" aria-label="What the checks found">
        <h2 className="serif insight-title">What the checks found</h2>
        <div className="hero-figure">
          <strong>{caught}</strong>
          <span>false <em>“done”</em> {caught === 1 ? 'claim' : 'claims'} caught</span>
        </div>
        <OutcomeBar t={all} showLegend />
      </section>

      <section className="insight-card" aria-label="Harness versus baseline">
        <h2 className="serif insight-title">Harness vs baseline</h2>
        <p className="insight-sub">Same runtime and prompts; only the harness checks.</p>
        <div className="arm-rows">
          {([['Harness', harness], ['Baseline', baseline]] as const).map(([name, t]) => (
            <div key={name} className="arm-row">
              <div className="arm-head">
                <span className="arm-name">{name}</span>
                <span className="arm-meta mono">
                  {t.passed + t.disagreed === 0 ? 'never checked' : `${t.passed} passed · ${t.disagreed} disagreed`}
                </span>
              </div>
              <OutcomeBar t={t} />
            </div>
          ))}
        </div>
      </section>
    </div>
  )
}

function App() {
  const [health, setHealth] = useState<Health | null>(null)
  const [executions, setExecutions] = useState<ExecutionSummary[] | null>(null)
  const [approvals, setApprovals] = useState<Approval[]>([])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [detail, setDetail] = useState<ExecutionDetail | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<Filter>('all')
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null)
  const [deciding, setDeciding] = useState<number | null>(null)

  async function refresh() {
    try {
      const [h, e, a] = await Promise.all([
        fetch('/api/health').then((r) => { if (!r.ok) throw Error('Health request failed'); return r.json() }),
        fetch('/api/executions').then((r) => { if (!r.ok) throw Error('Executions request failed'); return r.json() }),
        fetch('/api/approvals').then((r) => r.ok ? r.json() : { approvals: [] }),
      ])
      setHealth(h)
      setExecutions(e.executions || [])
      setApprovals(a.approvals || [])
      setErr(null)
      setLastUpdated(new Date())
      setSelectedId(current => current ?? e.executions?.[0]?.id ?? null)
    } catch (e: any) {
      setErr(String(e))
    }
  }

  async function decide(a: Approval, decision: 'approve' | 'reject', note = '') {
    setDeciding(a.id)
    try {
      const r = await fetch(`/api/executions/${a.execution_id}/approvals/${a.id}`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ decision, note, decided_by: 'dashboard' }),
      })
      if (!r.ok && r.status !== 409) throw Error(`decision failed (${r.status})`)
      // Jump to the execution the human just acted on, then refresh.
      setSelectedId(a.execution_id)
      await refresh()
    } catch (e: any) {
      setErr(String(e))
    } finally {
      setDeciding(null)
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
    return {
      total: executions.length,
      verified: executions.filter(e => e.verifier_ran && e.verified === true).length,
      attention: executions.filter(
        e => (e.verifier_ran && e.verified === false && !e.verifier_inconclusive)
          || e.status === 'failed',
      ).length,
      awaiting: executions.filter(e => e.status === 'awaiting_approval').length,
      running: executions.filter(e => e.status === 'running').length,
    }
  }, [executions])

  const visible = useMemo(() => (executions ?? []).filter(e => {
    const matchesQuery = `${e.task_id} ${e.instruction} ${e.id}`.toLowerCase().includes(query.trim().toLowerCase())
    const matchesFilter = filter === 'all' || e.mode === filter ||
      (filter === 'attention' && ((e.verifier_ran && e.verified === false && !e.verifier_inconclusive) || e.status === 'failed')) ||
      (filter === 'awaiting' && e.status === 'awaiting_approval')
    return matchesQuery && matchesFilter
  }), [executions, query, filter])

  return (
    <div className="app-root">
      <Rail provider={health?.provider} />
      <div className="dashboard-shell">
      <header className="topbar">
        {/* Wordmark only — the logo mark lives in the rail, as in the reference.
            The mark here is CSS-hidden until the rail drops away on small screens. */}
        <div className="brand"><span className="brand-mark" aria-hidden="true">P</span><div><strong>Portage</strong><span>Browser agent reliability</span></div></div>
        <div className="topbar-right">
          <span className={`connection ${err ? 'connection-error' : ''}`}><span className="connection-dot" />{err ? 'API unavailable' : health ? `${health.provider} · connected` : 'Connecting'}</span>
          <span className="version">v{health?.version ?? '0.1.0'}</span>
          <button className="refresh-button" type="button" onClick={() => void refresh()} aria-label="Refresh executions" title="Refresh executions">↻</button>
        </div>
      </header>

      {/* Everything below the pinned topbar is one scroll region: the overview
          can be taller than the viewport, so without this the workspace gets
          squeezed and its rows become unreachable. */}
      <div className="shell-scroll">
      <div className="overview">
        <div className="overview-heading"><div><div className="eyebrow">WORKSPACE OVERVIEW</div><h1>Execution monitor</h1></div><span className="updated">{lastUpdated ? `Updated ${lastUpdated.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}` : 'Waiting for data'}</span></div>
        <div className="stat-grid">
          <div className="stat-card"><span>Executions</span><strong>{stats?.total ?? ''}</strong><small>Recent runs</small></div>
          <div className="stat-card"><span>Verified</span><strong className="stat-good">{stats?.verified ?? ''}</strong><small>Checks passed</small></div>
          <div className="stat-card"><span>Needs attention</span><strong className="stat-bad">{stats?.attention ?? ''}</strong><small>Failed checks or runs</small></div>
          <div className="stat-card"><span>Awaiting you</span><strong className="stat-live">{stats?.awaiting ?? ''}</strong><small>Paused for approval</small></div>
          <div className="stat-card"><span>Running</span><strong className="stat-live">{stats?.running ?? ''}</strong><small>In progress</small></div>
        </div>
        {executions && executions.length > 0 && <InsightPanel executions={executions} />}
      </div>

      {approvals.length > 0 && (
        <ApprovalBanner approvals={approvals} deciding={deciding} onDecide={decide} />
      )}

      <main className="workspace">
        {/* LEFT: execution list */}
        <aside className="execution-panel">
          <div className="panel-heading"><div><h2>Executions</h2><p>{visible.length} shown</p></div><span className="panel-count">{executions?.length ?? ''}</span></div>
          <div className="list-controls">
            <label className="search-field"><span aria-hidden="true">⌕</span><input value={query} onChange={e => setQuery(e.target.value)} placeholder="Search tasks or runs" aria-label="Search executions" /></label>
            <div className="filter-row" role="group" aria-label="Filter executions">
              {(['all', 'harness', 'baseline', 'attention', 'awaiting'] as Filter[]).map(value => <button key={value} type="button" className={filter === value ? 'active' : ''} aria-pressed={filter === value} onClick={() => setFilter(value)}>{value === 'all' ? 'All' : value === 'attention' ? 'Attention' : value === 'awaiting' ? 'Awaiting' : value}</button>)}
            </div>
          </div>
          <div className="execution-list">
            {executions && executions.length === 0 && (
              <div className="p-4 text-xs text-stone-500">
                No executions yet. Run the benchmarks:
                <pre className="mt-2 bg-stone-100 border border-stone-200 p-2 rounded-lg text-[10px] mono text-stone-600 whitespace-pre-wrap">
PORTAGE_PROVIDER=scripted uv run python -m benchmarks.runner
                </pre>
              </div>
            )}
            {executions && executions.length > 0 && visible.length === 0 && <div className="empty-list">No executions match this search.</div>}
            {visible.map((e) => {
              const sel = selectedId === e.id
              return (
                <button
                  key={e.id}
                  aria-pressed={sel}
                  onClick={() => { if (!sel) { setDetail(null); setSelectedId(e.id) } }}
                  className={`execution-item ${sel ? 'selected' : ''}`}
                >
                  <div className="flex flex-wrap items-center gap-2 mb-1">
                    <ModeBadge mode={e.mode} />
                    <StatusBadge status={e.status} success={e.success} reason={e.reason} />
                    {e.verified != null && (
                      <span className={`text-[11px] font-semibold ${e.verified ? 'text-emerald-700' : 'text-rose-700'}`}>
                        {e.verified ? 'Verified' : 'Check failed'}
                      </span>
                    )}
                    <span className="text-[10px] text-stone-400 mono ml-auto">{fmtRel(e.created_at)}</span>
                  </div>
                  <div className="task-title"><span>{displayTask(e.task_id)}</span><span aria-hidden="true">→</span></div>
                  <div className="task-id mono">{e.task_id}</div>
                  <div className="text-[11px] text-stone-500 truncate mt-0.5">{e.instruction}</div>
                  <div className="text-[10px] text-stone-400 mono mt-1 flex items-center gap-3">
                    <span>{fmtMs(e.duration_ms)}</span>
                    <span>{(e.input_tokens + e.output_tokens).toLocaleString()} tok</span>
                    <span title={JSON.stringify(e.tier_counts || {})}>targets {Object.values(e.tier_counts || {}).reduce((a,b) => a+b, 0)}</span>
                    <TierBar counts={e.tier_counts || {}} />
                  </div>
                </button>
              )
            })}
          </div>
        </aside>

        {/* RIGHT: detail */}
        <section className="detail-panel">
          {!detail && (
            <div className="flex-1 flex items-center justify-center text-stone-400 text-sm">
              {executions?.length ? 'Select an execution' : 'Run benchmarks to populate'}
            </div>
          )}
          {detail && (
            <>
              <div className="border-b border-stone-200 px-6 py-4 flex items-start justify-between gap-6">
                <div className="min-w-0">
                  <div className="flex items-center gap-2 mb-1">
                    <ModeBadge mode={detail.execution.mode} />
                    <StatusBadge status={detail.execution.status} success={detail.execution.success} reason={detail.execution.reason} />
                    <span className="text-xs text-stone-400 mono">{detail.execution.id}</span>
                  </div>
                  <h2 className="detail-title">{displayTask(detail.execution.task_id)}</h2>
                  <div className="task-id mono">{detail.execution.task_id}</div>
                  <p className="text-xs text-stone-500 mt-1 truncate" title={detail.execution.instruction}>{detail.execution.instruction}</p>
                </div>
                <div className="text-right text-[11px] mono text-stone-500 shrink-0 space-y-0.5">
                  <div>steps <span className="text-stone-800 font-semibold">{detail.steps.length}</span></div>
                  <div>tokens <span className="text-stone-800 font-semibold">{(detail.execution.input_tokens + detail.execution.output_tokens).toLocaleString()}</span></div>
                  <div>duration <span className="text-stone-800 font-semibold">{fmtMs(detail.execution.duration_ms)}</span></div>
                  <div>reason <span className="text-stone-800 font-semibold">{detail.execution.reason || 'none'}</span></div>
                </div>
              </div>

              <Evidence detail={detail} deciding={deciding} onDecide={decide} />
              {detail.execution.goals.length > 0 && (
                <div className="border-b border-stone-200 px-6 py-3">
                  <div className="text-[10px] uppercase tracking-wider text-stone-400 mb-1.5 font-semibold">Plan</div>
                  <ol className="list-decimal list-inside text-xs text-stone-700 space-y-0.5">
                    {detail.execution.goals.map((g, i) => <li key={i} className="truncate" title={g}>{g}</li>)}
                  </ol>
                </div>
              )}

              <div className="shrink-0 overflow-x-auto">
                <table className="w-full text-xs mono">
                  <thead className="sticky top-0 bg-white border-b border-stone-200">
                    <tr className="text-stone-400">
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
                      <tr key={s.index} className="border-b border-stone-100 hover:bg-stone-50">
                        <td className="px-6 py-2 text-stone-400">{s.index}</td>
                        <td className="px-2 py-2">
                          <span className={s.ok ? 'text-stone-800 font-semibold' : 'text-rose-700 font-semibold'}>{s.action_kind}</span>
                        </td>
                        <td className="px-2 py-2 text-stone-600 break-words max-w-[280px]">
                          {targetLabel(s.action)}
                          {s.parse_error && <span className="text-rose-700"> · parse: {s.parse_error}</span>}
                          {s.error && <span className="text-rose-700" title={s.error}> · {s.error.slice(0, 100)}</span>}
                        </td>
                        <td className="px-2 py-2">
                          {s.tier && <TierPill tier={s.tier} />}
                        </td>
                        <td className="px-2 py-2 text-right text-stone-400">{s.reason_ms}ms</td>
                        <td className="px-2 py-2 text-right text-stone-400">{s.duration_ms}ms</td>
                        <td className="px-6 py-2 text-right text-stone-400">{s.input_tokens + s.output_tokens}</td>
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
      </div>
    </div>
  )
}

/* Slim left rail, echoing the reference. Deliberately not fake navigation:
   Portage is a single view, so the monitor glyph is an active-view marker and
   the only real link is help → the repo. */
function Rail({ provider }: { provider?: string }) {
  return (
    <nav className="app-rail" aria-label="Portage">
      <span className="rail-mark" aria-hidden="true">P</span>
      <span className="rail-btn active" aria-current="page" title="Execution monitor">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <path d="M3 12h4l2.5 6 5-14L17.5 12H21" />
        </svg>
      </span>
      <a
        className="rail-btn"
        href="https://github.com/thisisanubhav/portage-harness"
        target="_blank"
        rel="noreferrer"
        title="Portage on GitHub"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <circle cx="12" cy="12" r="9" />
          <path d="M9.6 9.3a2.5 2.5 0 1 1 3.3 2.4c-.6.2-.9.7-.9 1.3v.4" />
          <path d="M12 17h.01" />
        </svg>
      </a>
      <span className="rail-spacer" />
      <span className="rail-avatar" title={provider ? `provider: ${provider}` : 'provider'}>
        {(provider || 'p').slice(0, 2).toUpperCase()}
      </span>
    </nav>
  )
}

// The lead section (what the human is deciding on) is shown expanded, always
// visible; the longer page-element list sits behind an expander. The lead is
// the content being submitted for a consequential action, or the completion
// evidence for a low-confidence completion (the caller labels it). Must match
// the delimiter in runtime.py.
const PAGE_ELEMENTS_DELIM = '===PAGE ELEMENTS==='

function ApprovalSnapshot({ snapshot, leadLabel = 'Content the agent will submit' }: { snapshot: string; leadLabel?: string }) {
  const i = snapshot.indexOf(PAGE_ELEMENTS_DELIM)
  const fields = (i >= 0 ? snapshot.slice(0, i) : snapshot).trim()
  const elements = i >= 0 ? snapshot.slice(i + PAGE_ELEMENTS_DELIM.length).trim() : ''
  return (
    <div className="space-y-1">
      {fields && (
        <div className="text-[11px]">
          <div className="text-stone-500 mb-1 font-semibold">{leadLabel}</div>
          <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-words bg-white border border-violet-200 p-2.5 rounded-lg mono text-[10px] text-violet-900">{fields}</pre>
        </div>
      )}
      {elements && (
        <details className="text-[11px] text-stone-500">
          <summary className="cursor-pointer text-stone-500">Page elements</summary>
          <pre className="mt-1 max-h-60 overflow-auto whitespace-pre-wrap break-words bg-white border border-stone-200 p-2.5 rounded-lg mono text-[10px] text-stone-600">{elements}</pre>
        </details>
      )}
    </div>
  )
}

function ApprovalCard({ approval, deciding, onDecide, compact }: {
  approval: Approval
  deciding: number | null
  onDecide: (a: Approval, d: 'approve' | 'reject', note?: string) => void
  compact?: boolean
}) {
  const [note, setNote] = useState('')
  const busy = deciding === approval.id
  // A low-confidence completion isn't a consequential-action approval: the agent
  // said it's done but the checks couldn't confirm it. The decision — and the
  // copy — is "accept it" vs "send it back", not "approve" vs "reject". The API
  // verbs stay approve/reject either way.
  const isCompletion = approval.kind === 'low_confidence_completion'
  return (
    <div className="rounded-2xl border border-violet-200 bg-violet-50/70 p-4 space-y-2.5">
      <div className="flex items-start gap-3 flex-wrap">
        <span className="text-[10px] font-semibold uppercase tracking-wider px-2 py-0.5 border border-violet-300 bg-white rounded-full mono text-violet-700">
          {isCompletion ? 'Review completion' : 'Approval needed'}
        </span>
        <div className="min-w-0 text-xs">
          <div className="text-violet-900 font-semibold break-words">
            {isCompletion ? 'Agent reported done; the checks could not confirm it' : `${approval.action_kind} · ${approval.target_label}`}
          </div>
          <div className="text-stone-500 mono text-[11px] break-all">{approval.url}</div>
          {compact && <div className="text-stone-400 mono text-[11px]">run {approval.execution_id} · step {approval.step_index}</div>}
        </div>
      </div>
      {approval.snapshot && <ApprovalSnapshot snapshot={approval.snapshot} leadLabel={isCompletion ? 'Completion evidence' : 'Content the agent will submit'} />}
      <div className="flex items-center gap-2 flex-wrap">
        <input
          value={note}
          onChange={e => setNote(e.target.value)}
          placeholder={isCompletion ? "What's missing? (sent back to the agent)" : 'Optional guidance if you reject…'}
          aria-label="Guidance note"
          className="flex-1 min-w-[160px] bg-white border border-stone-300 rounded-full px-3.5 py-1.5 text-xs text-stone-800 placeholder:text-stone-400"
        />
        <button
          type="button"
          disabled={busy}
          onClick={() => onDecide(approval, 'approve', note)}
          className="text-xs font-semibold px-4 py-1.5 rounded-full border border-emerald-700 bg-emerald-700 text-white hover:bg-emerald-800 disabled:opacity-50"
        >{busy ? '…' : isCompletion ? 'Accept as complete' : 'Approve'}</button>
        <button
          type="button"
          disabled={busy}
          onClick={() => onDecide(approval, 'reject', note)}
          className="text-xs font-semibold px-4 py-1.5 rounded-full border border-rose-300 bg-white text-rose-700 hover:bg-rose-50 disabled:opacity-50"
        >{busy ? '…' : isCompletion ? 'Not done, send back' : 'Reject'}</button>
      </div>
    </div>
  )
}

function ApprovalBanner({ approvals, deciding, onDecide }: {
  approvals: Approval[]
  deciding: number | null
  onDecide: (a: Approval, d: 'approve' | 'reject', note?: string) => void
}) {
  return (
    <div className="mx-5 mb-5 rounded-2xl border border-violet-200 bg-white p-4 shadow-sm">
      <div className="flex items-center gap-2.5 mb-3 flex-wrap">
        <span className="relative flex h-2 w-2"><span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-violet-500 opacity-75" /><span className="relative inline-flex rounded-full h-2 w-2 bg-violet-600" /></span>
        <h2 className="serif text-base font-semibold text-stone-900">{approvals.length} item{approvals.length > 1 ? 's' : ''} waiting for you</h2>
        <span className="text-xs text-stone-500">{approvals.every(a => a.kind === 'low_confidence_completion')
          ? 'The agent reported done but the checks could not confirm it; accept it or send it back.'
          : 'The agent paused before a consequential step and is holding the page.'}</span>
      </div>
      <div className="grid gap-3 md:grid-cols-2">
        {approvals.map(a => <ApprovalCard key={a.id} approval={a} deciding={deciding} onDecide={onDecide} compact />)}
      </div>
    </div>
  )
}

function Evidence({ detail, deciding, onDecide }: {
  detail: ExecutionDetail
  deciding: number | null
  onDecide: (a: Approval, d: 'approve' | 'reject', note?: string) => void
}) {
  const { verification, recovery, execution, approvals, awaiting } = detail
  const passed = verification?.checks.filter(c => c.ok).length
  const resolved = (approvals ?? []).filter(a => a.status !== 'pending')
  return (
    <section aria-label="Verification" className="border-b border-stone-200 px-6 py-4 space-y-3">
      {awaiting && (
        <ApprovalCard approval={awaiting} deciding={deciding} onDecide={onDecide} />
      )}
      <div className="flex items-center gap-3">
        <h2 className="serif text-base font-semibold text-stone-900">Verification</h2>
        {verification ? (
          <strong className={verification.passed ? 'text-emerald-700' : 'text-rose-700'}>
            {verification.passed ? 'Passed' : 'Failed'}
          </strong>
        ) : (
          <span className="text-xs text-stone-500">
            {execution.mode === 'baseline' ? 'Not checked in baseline' : 'No checks recorded'}
          </span>
        )}
        {verification && <span className="ml-auto text-xs mono text-stone-500">
          {passed} of {verification.checks.length} passed · {fmtMs(verification.duration_ms)}
        </span>}
      </div>
      {verification?.checks.map((check, i) => (
        <div key={i} className="flex gap-3 items-start text-xs">
          <span className={`mono font-semibold shrink-0 ${check.ok ? 'text-emerald-700' : 'text-rose-700'}`}>{check.ok ? 'PASS' : 'FAIL'}</span>
          <div className="min-w-0">
            <div className="font-semibold text-stone-800">{check.name.replaceAll('-', ' ')} <span className="text-stone-400 mono font-normal">{check.kind}</span></div>
            <p className="mt-1 text-stone-500 whitespace-pre-wrap break-words">{check.detail}</p>
          </div>
        </div>
      ))}
      {recovery.length > 0 && (
        <div className="bg-sky-50 border border-sky-200 border-l-4 border-l-sky-500 rounded-r-xl px-3.5 py-2.5 text-xs space-y-1">
          <h3 className="text-sky-900 font-semibold">Recovery history</h3>
          {recovery.map((event, i) => (
            <p key={i} className="text-stone-600 break-words">
              Step {event.step_index} · {event.kind} · {event.detail}
            </p>
          ))}
        </div>
      )}
      {resolved.length > 0 && (
        <div className="bg-violet-50 border border-violet-200 border-l-4 border-l-violet-500 rounded-r-xl px-3.5 py-2.5 text-xs space-y-1">
          <h3 className="text-violet-900 font-semibold">Human decisions</h3>
          {resolved.map((a) => (
            <p key={a.id} className="text-stone-600 break-words">
              Step {a.step_index} · {a.action_kind} {a.target_label} ·{' '}
              <span className={a.status === 'approved' ? 'text-emerald-700 font-semibold' : a.status === 'rejected' ? 'text-rose-700 font-semibold' : 'text-stone-400'}>{a.status}</span>
              {a.decided_by && <span className="text-stone-400"> by {a.decided_by}</span>}
              {a.note && <span className="text-stone-500">: “{a.note}”</span>}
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
    tier === 'role+name' ? 'text-emerald-800 bg-emerald-50 border-emerald-200' :
    tier === 'label' ? 'text-sky-800 bg-sky-50 border-sky-200' :
    tier === 'placeholder' ? 'text-indigo-800 bg-indigo-50 border-indigo-200' :
    tier === 'text' ? 'text-amber-800 bg-amber-50 border-amber-200' :
    tier === 'vision' ? 'text-fuchsia-800 bg-fuchsia-50 border-fuchsia-200' :
    'text-rose-800 bg-rose-50 border-rose-200'
  return <span className={`text-[10px] px-2 py-0.5 border rounded-full ${cls}`}>{tier}</span>
}

export default App
