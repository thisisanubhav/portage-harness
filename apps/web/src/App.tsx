import { useEffect, useState } from 'react'

type Health = { status: string; version: string; provider: string }

function App() {
  const [health, setHealth] = useState<Health | null>(null)
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    fetch('/api/health')
      .then((r) => (r.ok ? r.json() : Promise.reject(r.statusText)))
      .then(setHealth)
      .catch((e) => setErr(String(e)))
  }, [])

  return (
    <div className="min-h-screen flex flex-col">
      <header className="border-b border-neutral-800 px-6 py-3 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <div className="h-5 w-5 rounded-sm bg-neutral-200" aria-hidden />
          <span className="font-semibold tracking-tight">Portage</span>
          <span className="text-xs text-neutral-500 mono">reliability harness</span>
        </div>
        <div className="text-xs mono text-neutral-400">
          {health ? (
            <span>
              v{health.version} · {health.provider} · <span className="text-emerald-400">{health.status}</span>
            </span>
          ) : err ? (
            <span className="text-rose-400">api unreachable</span>
          ) : (
            <span>connecting…</span>
          )}
        </div>
      </header>

      <main className="flex-1 grid grid-cols-12 gap-0">
        <aside className="col-span-3 border-r border-neutral-800 p-4">
          <div className="text-xs uppercase tracking-wider text-neutral-500 mb-2">Task</div>
          <textarea
            placeholder="Describe a task in natural language…"
            className="w-full h-32 bg-neutral-900 border border-neutral-800 rounded px-3 py-2 text-sm resize-none focus:outline-none focus:border-neutral-600"
          />
          <button
            type="button"
            className="mt-3 w-full bg-neutral-100 text-neutral-900 text-sm font-medium rounded px-3 py-2 hover:bg-white transition"
          >
            Run
          </button>
          <div className="mt-6 text-xs uppercase tracking-wider text-neutral-500 mb-2">History</div>
          <div className="text-xs text-neutral-500">No executions yet.</div>
        </aside>

        <section className="col-span-6 border-r border-neutral-800 flex flex-col">
          <div className="border-b border-neutral-800 px-4 py-2 text-xs uppercase tracking-wider text-neutral-500">
            Browser
          </div>
          <div className="flex-1 flex items-center justify-center text-neutral-600 text-sm">
            Waiting for execution…
          </div>
        </section>

        <aside className="col-span-3 flex flex-col">
          <div className="border-b border-neutral-800 px-4 py-2 text-xs uppercase tracking-wider text-neutral-500">
            Plan
          </div>
          <div className="flex-1 p-4 text-xs text-neutral-500">No plan.</div>
          <div className="border-t border-neutral-800 px-4 py-2 text-xs uppercase tracking-wider text-neutral-500">
            Telemetry
          </div>
          <div className="p-4 text-xs mono text-neutral-500 space-y-1">
            <div>steps: —</div>
            <div>tokens: —</div>
            <div>latency: —</div>
          </div>
        </aside>
      </main>
    </div>
  )
}

export default App
