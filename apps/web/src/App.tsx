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
  if (!iso) return '—'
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
    humanOk ? 'text-violet-200 bg-violet-950 border-violet-800' :
    status === 'completed' && success ? 'text-neutral-300 bg-neutral-900 border-neutral-700' :
    status === 'completed' ? 'text-amber-300 bg-amber-950 border-amber-900' :
    status === 'awaiting_approval' ? 'text-violet-200 bg-violet-950 border-violet-800' :
    status === 'interrupted' ? 'text-sky-300 bg-sky-950 border-sky-900' :
    status === 'failed' ? 'text-rose-300 bg-rose-950 border-rose-900' :
    status === 'running' ? 'text-neutral-300 bg-neutral-800 border-neutral-700' :
    'text-neutral-400 bg-neutral-900 border-neutral-800'
  const label = humanOk ? 'You accepted' : success ? 'Agent done' : status === 'awaiting_approval' ? 'Awaiting you' : status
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
  const order = ['role+name', 'label', 'placeholder', 'text', 'css', 'vision']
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
          tier === 'vision' ? 'bg-fuchsia-500' :
          'bg-rose-500'
        return <div key={tier} className={bg} style={{ width: `${w}%` }} />
      })}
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
      verified: executions.filter(e => e.verified === true).length,
      attention: executions.filter(e => e.verified === false || e.status === 'failed').length,
      awaiting: executions.filter(e => e.status === 'awaiting_approval').length,
      running: executions.filter(e => e.status === 'running').length,
    }
  }, [executions])

  const visible = useMemo(() => (executions ?? []).filter(e => {
    const matchesQuery = `${e.task_id} ${e.instruction} ${e.id}`.toLowerCase().includes(query.trim().toLowerCase())
    const matchesFilter = filter === 'all' || e.mode === filter ||
      (filter === 'attention' && (e.verified === false || e.status === 'failed')) ||
      (filter === 'awaiting' && e.status === 'awaiting_approval')
    return matchesQuery && matchesFilter
  }), [executions, query, filter])

  return (
    <div className="dashboard-shell">
      <header className="topbar">
        <div className="brand"><span className="brand-mark" aria-hidden="true">P</span><div><strong>Portage</strong><span>Browser agent reliability</span></div></div>
        <div className="topbar-right">
          <span className={`connection ${err ? 'connection-error' : ''}`}><span className="connection-dot" />{err ? 'API unavailable' : health ? `${health.provider} · connected` : 'Connecting'}</span>
          <span className="version">v{health?.version ?? '0.1.0'}</span>
          <button className="refresh-button" type="button" onClick={() => void refresh()} aria-label="Refresh executions" title="Refresh executions">↻</button>
        </div>
      </header>

      <div className="overview">
        <div className="overview-heading"><div><div className="eyebrow">WORKSPACE OVERVIEW</div><h1>Execution monitor</h1><p>Inspect what the agent did and what the checks found.</p></div><span className="updated">{lastUpdated ? `Updated ${lastUpdated.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}` : 'Waiting for data'}</span></div>
        <div className="stat-grid">
          <div className="stat-card"><span>Executions</span><strong>{stats?.total ?? '—'}</strong><small>Recent runs</small></div>
          <div className="stat-card"><span>Verified</span><strong className="stat-good">{stats?.verified ?? '—'}</strong><small>Checks passed</small></div>
          <div className="stat-card"><span>Needs attention</span><strong className="stat-bad">{stats?.attention ?? '—'}</strong><small>Failed checks or runs</small></div>
          <div className="stat-card"><span>Awaiting you</span><strong className="stat-live">{stats?.awaiting ?? '—'}</strong><small>Paused for approval</small></div>
          <div className="stat-card"><span>Running</span><strong className="stat-live">{stats?.running ?? '—'}</strong><small>In progress</small></div>
        </div>
      </div>

      {approvals.length > 0 && (
        <ApprovalBanner approvals={approvals} deciding={deciding} onDecide={decide} />
      )}

      <main className="workspace">
        {/* LEFT: execution list */}
        <aside className="execution-panel">
          <div className="panel-heading"><div><h2>Executions</h2><p>{visible.length} shown</p></div><span className="panel-count">{executions?.length ?? '—'}</span></div>
          <div className="list-controls">
            <label className="search-field"><span aria-hidden="true">⌕</span><input value={query} onChange={e => setQuery(e.target.value)} placeholder="Search tasks or runs" aria-label="Search executions" /></label>
            <div className="filter-row" role="group" aria-label="Filter executions">
              {(['all', 'harness', 'baseline', 'attention', 'awaiting'] as Filter[]).map(value => <button key={value} type="button" className={filter === value ? 'active' : ''} aria-pressed={filter === value} onClick={() => setFilter(value)}>{value === 'all' ? 'All' : value === 'attention' ? 'Attention' : value === 'awaiting' ? 'Awaiting' : value}</button>)}
            </div>
          </div>
          <div className="execution-list">
            {executions && executions.length === 0 && (
              <div className="p-4 text-xs text-neutral-500">
                No executions yet. Run the benchmarks:
                <pre className="mt-2 bg-neutral-900 p-2 rounded text-[10px] mono text-neutral-400 whitespace-pre-wrap">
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
                      <span className={`text-[11px] font-medium ${e.verified ? 'text-emerald-400' : 'text-rose-400'}`}>
                        {e.verified ? 'Verified' : 'Check failed'}
                      </span>
                    )}
                    <span className="text-[10px] text-neutral-500 mono ml-auto">{fmtRel(e.created_at)}</span>
                  </div>
                  <div className="task-title"><span>{displayTask(e.task_id)}</span><span aria-hidden="true">→</span></div>
                  <div className="task-id mono">{e.task_id}</div>
                  <div className="text-[11px] text-neutral-500 truncate mt-0.5">{e.instruction}</div>
                  <div className="text-[10px] text-neutral-500 mono mt-1 flex items-center gap-3">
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
                    <StatusBadge status={detail.execution.status} success={detail.execution.success} reason={detail.execution.reason} />
                    <span className="text-xs text-neutral-500 mono">{detail.execution.id}</span>
                  </div>
                  <h2 className="detail-title">{displayTask(detail.execution.task_id)}</h2>
                  <div className="task-id mono">{detail.execution.task_id}</div>
                  <p className="text-xs text-neutral-400 mt-1">{detail.execution.instruction}</p>
                </div>
                <div className="text-right text-[11px] mono text-neutral-400 shrink-0 space-y-0.5">
                  <div>steps <span className="text-neutral-200">{detail.steps.length}</span></div>
                  <div>tokens <span className="text-neutral-200">{(detail.execution.input_tokens + detail.execution.output_tokens).toLocaleString()}</span></div>
                  <div>duration <span className="text-neutral-200">{fmtMs(detail.execution.duration_ms)}</span></div>
                  <div>reason <span className="text-neutral-200">{detail.execution.reason || '—'}</span></div>
                </div>
              </div>

              <Evidence detail={detail} deciding={deciding} onDecide={decide} />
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

// The lead section (what the human is deciding on) is shown expanded, always
// visible; the longer page-element list sits behind an expander. The lead is
// the content being submitted for a consequential action, or the completion
// evidence for a low-confidence completion — the caller labels it. Must match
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
          <div className="text-neutral-500 mb-1">{leadLabel}</div>
          <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-words bg-neutral-950 p-2 rounded mono text-[10px] text-violet-100">{fields}</pre>
        </div>
      )}
      {elements && (
        <details className="text-[11px] text-neutral-400">
          <summary className="cursor-pointer text-neutral-500">Page elements</summary>
          <pre className="mt-1 max-h-60 overflow-auto whitespace-pre-wrap break-words bg-neutral-950 p-2 rounded mono text-[10px] text-neutral-400">{elements}</pre>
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
    <div className="rounded-lg border border-violet-800 bg-violet-950/40 p-3 space-y-2">
      <div className="flex items-start gap-3 flex-wrap">
        <span className="text-[10px] font-medium uppercase tracking-wider px-1.5 py-0.5 border border-violet-700 rounded mono text-violet-200">
          {isCompletion ? 'Review completion' : 'Approval needed'}
        </span>
        <div className="min-w-0 text-xs">
          <div className="text-violet-100 font-medium break-words">
            {isCompletion ? 'Agent reported done — the checks could not confirm it' : `${approval.action_kind} · ${approval.target_label}`}
          </div>
          <div className="text-neutral-400 mono text-[11px] break-all">{approval.url}</div>
          {compact && <div className="text-neutral-500 mono text-[11px]">run {approval.execution_id} · step {approval.step_index}</div>}
        </div>
      </div>
      {approval.snapshot && <ApprovalSnapshot snapshot={approval.snapshot} leadLabel={isCompletion ? 'Completion evidence' : 'Content the agent will submit'} />}
      <div className="flex items-center gap-2 flex-wrap">
        <input
          value={note}
          onChange={e => setNote(e.target.value)}
          placeholder={isCompletion ? "What's missing? (sent back to the agent)" : 'Optional guidance if you reject…'}
          aria-label="Guidance note"
          className="flex-1 min-w-[160px] bg-neutral-950 border border-neutral-700 rounded px-2 py-1 text-xs text-neutral-200 placeholder:text-neutral-600"
        />
        <button
          type="button"
          disabled={busy}
          onClick={() => onDecide(approval, 'approve', note)}
          className="text-xs font-medium px-3 py-1 rounded border border-emerald-700 bg-emerald-950 text-emerald-200 hover:bg-emerald-900 disabled:opacity-50"
        >{busy ? '…' : isCompletion ? 'Accept as complete' : 'Approve'}</button>
        <button
          type="button"
          disabled={busy}
          onClick={() => onDecide(approval, 'reject', note)}
          className="text-xs font-medium px-3 py-1 rounded border border-rose-800 bg-rose-950 text-rose-200 hover:bg-rose-900 disabled:opacity-50"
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
    <div className="mx-4 mt-3 rounded-xl border border-violet-800 bg-violet-950/30 p-3">
      <div className="flex items-center gap-2 mb-2">
        <span className="relative flex h-2 w-2"><span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-violet-400 opacity-75" /><span className="relative inline-flex rounded-full h-2 w-2 bg-violet-400" /></span>
        <h2 className="text-sm font-medium text-violet-100">{approvals.length} item{approvals.length > 1 ? 's' : ''} waiting for you</h2>
        <span className="text-xs text-neutral-400">{approvals.every(a => a.kind === 'low_confidence_completion')
          ? 'The agent reported done but the checks could not confirm it — accept it or send it back.'
          : 'The agent paused before a consequential step and is holding the page.'}</span>
      </div>
      <div className="grid gap-2 md:grid-cols-2">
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
    <section aria-label="Verification" className="border-b border-neutral-800 px-6 py-4 space-y-3">
      {awaiting && (
        <ApprovalCard approval={awaiting} deciding={deciding} onDecide={onDecide} />
      )}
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
      {resolved.length > 0 && (
        <div className="bg-violet-950/30 border-l-2 border-violet-500 pl-3 py-2 text-xs space-y-1">
          <h3 className="text-violet-200 font-medium">Human decisions</h3>
          {resolved.map((a) => (
            <p key={a.id} className="text-neutral-300 break-words">
              Step {a.step_index} · {a.action_kind} {a.target_label} ·{' '}
              <span className={a.status === 'approved' ? 'text-emerald-400' : a.status === 'rejected' ? 'text-rose-400' : 'text-neutral-500'}>{a.status}</span>
              {a.decided_by && <span className="text-neutral-500"> by {a.decided_by}</span>}
              {a.note && <span className="text-neutral-400"> — “{a.note}”</span>}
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
    tier === 'vision' ? 'text-fuchsia-300 bg-fuchsia-950 border-fuchsia-900' :
    'text-rose-300 bg-rose-950 border-rose-900'
  return <span className={`text-[10px] px-1.5 py-0.5 border rounded ${cls}`}>{tier}</span>
}

export default App
