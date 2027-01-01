import { useEffect, useRef, useState } from 'react'
import { downloadTable } from './api.js'
import Chart from './Chart.jsx'

// A built table beside a list: its rows, or a chart of them.
export default function TableView({ table, onClose }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [chart, setChart] = useState(false)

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

  // On a narrow window it isn't beside the list, so bring it into view.
  const top = useRef(null)
  useEffect(() => { top.current.scrollIntoView({ block: 'nearest' }) }, [])

  return (
    <div className="pane preview rows" ref={top} role="region" aria-label={`Rows of ${table.name}`}>
      <div className="row">
        <h3>{table.name}</h3>
        {!chart && <span className="muted">{table.truncated ? `First ${table.rows.length} rows. Downloads include every row.` : `${table.rows.length} ${table.rows.length === 1 ? 'row' : 'rows'}`}</span>}
        <button className="end" onClick={onClose}>Close</button>
      </div>
      <nav className="tabs" aria-label={`Show ${table.name} as`}>
        {[[false, 'Table'], [true, 'Chart']].map(([on, text]) => (
          <button key={text} aria-current={chart === on ? 'true' : undefined} onClick={() => setChart(on)}>{text}</button>
        ))}
      </nav>
      {chart ? <Chart id={table.id} /> : (
        <>
          <div className="row">
            <button disabled={busy} onClick={() => download('xlsx')}>Download for Excel</button>
            <button disabled={busy} onClick={() => download('csv')}>Download CSV</button>
            {busy && <span className="muted">Preparing the file…</span>}
          </div>
          {error && <p className="notice bad" role="alert">{error}</p>}
          <Rows table={table} />
        </>
      )}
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
