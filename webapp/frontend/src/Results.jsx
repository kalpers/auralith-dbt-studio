import { useState } from 'react'
import { api, downloadTable, keepAsText } from './api.js'

const LABELS = { success: 'Built', pass: 'Passed', error: 'Failed', warn: 'Warning', skipped: 'Skipped' }

export default function Results({ run, onRebuild, title = 'Results', failures = '/failures/' }) {
  const [preview, setPreview] = useState(null)
  const [previewError, setPreviewError] = useState('')

  if (run.state === 'running') {
    return <section aria-live="polite"><h2>{title}</h2><p>dbt is running…</p></section>
  }

  async function show(id) {
    setPreviewError('')
    try {
      setPreview({ id, ...(await api(`/preview/${encodeURIComponent(id)}`)) })
    } catch (e) {
      setPreview(null)
      setPreviewError(e.message)
    }
  }

  const canRebuild = !run.full_refresh
  const outcome = describe(run)
  return (
    <section aria-live="polite">
      <h2>{title}</h2>
      <p className={`notice ${outcome.kind}`}>{outcome.text} in {run.seconds} s{counts(run.results)}.</p>
      <p className="muted">Started {new Date(run.started_at).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}</p>

      {run.problems.map((p, i) => (
        <div className="item" key={i}>
          {p.file && <code>{p.file}{p.line ? `, line ${p.line}` : ''}</code>}
          <Problem problem={p} onRebuild={canRebuild && onRebuild} />
        </div>
      ))}

      {run.results.map((r) => (
        <div className="item" key={r.id}>
          <div className="row">
            <span className={`status ${r.status}`}>{LABELS[r.status] ?? r.status}</span>
            <strong>{r.name}</strong>
            <span className="muted">{r.type === 'test' ? 'check' : r.type}</span>
            {r.can_preview && <button className="end" onClick={() => show(r.id)}>View rows</button>}
          </div>
          {r.problem && <Problem problem={r.problem} seed={r.name} onRebuild={canRebuild && onRebuild} />}
          {r.can_show && <FailingRows path={failures + encodeURIComponent(r.id)} />}
          {r.status === 'skipped' && (
            <p className="muted">
              {r.blocked_by?.length ? `Not built because ${r.blocked_by.join(' and ')} failed.`
                : r.blocked_by_checks?.length ? `Not built because a check on ${r.blocked_by_checks.join(' and ')} didn’t pass.`
                : 'Not built because something it depends on failed.'}
            </p>
          )}
        </div>
      ))}

      {previewError && <p className="notice bad" role="alert">{previewError}</p>}
      {preview && <Preview key={preview.id} table={preview} onClose={() => setPreview(null)} />}

      {run.log && <details><summary>Full dbt output</summary><pre>{run.log}</pre></details>}
    </section>
  )
}

// A check that found bad rows isn't a broken build, but one that couldn't run is.
function describe(run) {
  if (run.ok) return { kind: 'good', text: 'The build succeeded' }
  const checks = run.results.filter((r) => r.can_show && r.status === 'error').length
  const broken = run.problems.some((p) => p.level !== 'warn') || run.results.some((r) => !r.can_show && r.status === 'error')
  if (!checks || broken) return { kind: 'bad', text: 'The build failed' }
  const found = `${checks} ${checks === 1 ? 'check' : 'checks'} found problems`
  const missing = run.results.filter((r) => r.type !== 'test' && r.status === 'skipped').length
  return {
    kind: 'warn',
    text: missing ? `${found}, so ${missing} ${missing === 1 ? 'table wasn’t' : 'tables weren’t'} built. Finished` : `Everything was built, but ${found}. Finished`,
  }
}

function FailingRows({ path }) {
  const [table, setTable] = useState(null)
  const [error, setError] = useState('')

  async function show() {
    setError('')
    try {
      setTable(await api(path))
    } catch (e) {
      setError(e.message)
    }
  }

  if (!table) {
    return (
      <div className="choices">
        <button onClick={show}>Show these rows</button>
        {error && <p className="notice bad" role="alert">{error}</p>}
      </div>
    )
  }
  return (
    <div className="choices">
      <div className="row">
        <span className="muted">
          {table.truncated ? `First ${table.rows.length} of ${table.total.toLocaleString()} rows` : `${table.total} ${table.total === 1 ? 'row' : 'rows'}`} in {table.name}
        </span>
        <button onClick={() => setTable(null)}>Hide</button>
      </div>
      <Rows table={table} />
    </div>
  )
}

function Problem({ problem, seed, onRebuild }) {
  const [kept, setKept] = useState(false)
  const [error, setError] = useState('')

  async function keep() {
    setError('')
    try {
      await keepAsText(seed, problem.columns)
      setKept(true)
    } catch (e) {
      setError(e.message)
    }
  }

  return (
    <div className="problem">
      <h3>{problem.title}</h3>
      <p>{problem.explanation}</p>
      <p><strong>How to fix it:</strong> {problem.fix}</p>
      {problem.sql && <p className="muted">For whoever edits the project files: {problem.sql}</p>}
      {problem.action === 'full_refresh' && onRebuild && <button onClick={onRebuild}>Rebuild from scratch</button>}
      {problem.action === 'keep_text' && !kept && <button onClick={keep}>Keep as text</button>}
      {kept && (
        <p className="good" role="status">
          Saved. Now rebuild from scratch{onRebuild ? '' : ' again'} so the table is recreated.
        </p>
      )}
      {kept && onRebuild && <button onClick={onRebuild}>Rebuild from scratch</button>}
      {error && <p className="notice bad" role="alert">{error}</p>}
      {problem.raw && <details><summary>Original message</summary><pre>{problem.raw}</pre></details>}
    </div>
  )
}

function Preview({ table, onClose }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function download(format) {
    setBusy(true)
    setError('')
    try {
      await downloadTable(table.id, table.name, format)
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="preview">
      <div className="row">
        <h3>{table.name}</h3>
        <span className="muted">{table.truncated ? `First ${table.rows.length} rows. Downloads include every row.` : `${table.rows.length} ${table.rows.length === 1 ? 'row' : 'rows'}`}</span>
        <button className="end" onClick={onClose}>Close</button>
      </div>
      <div className="row">
        <button disabled={busy} onClick={() => download('xlsx')}>Download for Excel</button>
        <button disabled={busy} onClick={() => download('csv')}>Download CSV</button>
        {busy && <span className="muted">Preparing the file…</span>}
      </div>
      {error && <p className="notice bad" role="alert">{error}</p>}
      <Rows table={table} />
    </div>
  )
}

export function Rows({ table }) {
  const checked = (name) => (table.column && name.toLowerCase() === table.column.toLowerCase() ? 'checked' : '')
  return (
    <div className="scroll">
      <table>
        <thead><tr>{table.columns.map((c, i) => <th key={i} className={checked(c)}>{c}</th>)}</tr></thead>
        <tbody>
          {table.rows.map((row, i) => (
            <tr key={i}>{row.map((v, j) => <td key={j} className={`${typeof v === 'number' ? 'number' : ''} ${checked(table.columns[j])}`}>{v === null ? <em>blank</em> : String(v)}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function counts(results) {
  const parts = ['error', 'warn', 'skipped', 'success', 'pass']
    .map((s) => [results.filter((r) => r.status === s).length, LABELS[s].toLowerCase()])
    .filter(([n]) => n)
    .map(([n, label]) => `${n} ${label}`)
  return parts.length ? `: ${parts.join(', ')}` : ''
}
