import { useRef, useState } from 'react'
import { deleteSeed, keepAsText, restoreSeed, swapSeed, uploadSeed } from './api.js'
import DescribeLink from './DescribeLink.jsx'
import ConfirmDelete from './ConfirmDelete.jsx'

const REBUILD = 'Its columns have changed, so open the ▾ menu beside “Run dbt build” and choose “Rebuild from scratch”.'
const NEXT = 'Run a build to load it.'

export default function Seeds({ seeds, deleted, disabled, onSaved }) {
  const input = useRef(null)
  const [busy, setBusy] = useState(false)
  const [dragging, setDragging] = useState(false)
  const [asking, setAsking] = useState(null)
  const [message, setMessage] = useState(null) // { kind, text, file?, sheet?, sheets?, codes? }
  const blocked = disabled || busy

  async function send(file, overwrite = false, sheet) {
    if (!file || blocked) return
    setBusy(true)
    setMessage(null)
    try {
      const seed = await uploadSeed(file, overwrite, sheet)
      const rows = `${seed.rows.toLocaleString()} ${seed.rows === 1 ? 'row' : 'rows'}`
      const [renamed] = seed.renamed
      setMessage({
        kind: seed.note ? 'warn' : 'good',
        codes: seed,
        text: `${seed.replaced ? 'Replaced' : 'Added'} ${seed.name}.csv with ${rows}. ` +
          (renamed ? `Column names were tidied, such as “${renamed[0]}” to ${renamed[1]}. ` : '') +
          (seed.columns_changed ? REBUILD : NEXT) + (seed.note ? ` ${seed.note}` : ''),
      })
      onSaved()
    } catch (e) {
      setMessage(e.sheets
        ? { kind: 'warn', text: `Which sheet of ${file.name} should be loaded?`, file, sheets: e.sheets }
        : e.exists
        ? { kind: 'warn', text: `${e.exists}.csv already exists. You can undo this after replacing it.`, file, sheet }
        : { kind: 'bad', text: e.message })
    } finally {
      setBusy(false)
    }
  }

  async function swap(name) {
    setBusy(true)
    setMessage(null)
    try {
      const seed = await swapSeed(name)
      const what = seed.action === 'undo' ? `Put back the previous ${seed.name}.csv.` : `Put back the newer ${seed.name}.csv.`
      setMessage({
        kind: seed.note ? 'warn' : 'good',
        codes: seed,
        text: `${what} ${seed.columns_changed ? REBUILD : NEXT}${seed.note ? ` ${seed.note}` : ''}`,
      })
      onSaved()
    } catch (e) {
      setMessage({ kind: 'bad', text: e.message })
    } finally {
      setBusy(false)
    }
  }

  async function change(action) {
    setAsking(null)
    setBusy(true)
    setMessage(null)
    try {
      setMessage({ kind: 'good', text: await action() })
      onSaved()
    } catch (e) {
      setMessage({ kind: 'bad', text: e.message })
    } finally {
      setBusy(false)
    }
  }

  const remove = (name, dropTable) => change(async () => {
    const gone = await deleteSeed(name, dropTable)
    return `Deleted ${gone.name}.csv${gone.table_removed ? ' and its table' : ''}. You can bring it back from “Deleted seeds”.`
  })

  const restore = (name) => change(async () => `Brought back ${(await restoreSeed(name)).name}.csv. ${NEXT}`)

  async function keep(seed) {
    setBusy(true)
    try {
      const kept = await keepAsText(seed.name, seed.number_codes)
      const rebuild = kept.needs_rebuild || seed.columns_changed
      setMessage({
        kind: 'good',
        text: `${kept.columns.join(', ')} will stay as text. ` +
          (rebuild ? 'Open the ▾ menu beside “Run dbt build” and choose “Rebuild from scratch”, so the table is recreated.' : NEXT),
      })
    } catch (e) {
      setMessage({ kind: 'bad', text: e.message })
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <div
        className={`drop${dragging ? ' over' : ''}`}
        onDragOver={(e) => { e.preventDefault(); setDragging(true) }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => { e.preventDefault(); setDragging(false); send(e.dataTransfer.files[0]) }}
      >
        <button disabled={blocked} onClick={() => input.current.click()}>{busy ? 'Uploading…' : 'Choose a file'}</button>
        <span className="muted">or drop a CSV or Excel file here. The file name becomes the table name.</span>
        <input
          ref={input} type="file" accept=".csv,.xlsx,.xlsm" hidden aria-label="CSV or Excel file"
          onChange={(e) => { send(e.target.files[0]); e.target.value = '' }}
        />
      </div>
      {message && (
        <div className={`notice ${message.kind}`} role="status">
          {message.text}
          {message.codes?.number_codes.length > 0 && (
            <div className="row">
              <button disabled={blocked} onClick={() => keep(message.codes)}>Keep as text</button>
            </div>
          )}
          {message.sheets && (
            <div className="row">
              {message.sheets.map((name) => (
                <button key={name} disabled={blocked} onClick={() => send(message.file, false, name)}>{name}</button>
              ))}
              <button onClick={() => setMessage(null)}>Cancel</button>
            </div>
          )}
          {message.file && !message.sheets && (
            <div className="row">
              <button disabled={blocked} onClick={() => send(message.file, true, message.sheet)}>Replace it</button>
              <button onClick={() => setMessage(null)}>Keep the current file</button>
            </div>
          )}
        </div>
      )}
      {seeds.length === 0 && <p className="muted">No seeds yet. Upload a CSV or Excel file to add one.</p>}
      <ul className="seeds">
        {seeds.map((s) => (
          <li key={s.name}>
            <div className="row" role="group" aria-label={`${s.name}.csv`}>
            {s.name}.csv <span>{size(s.bytes)}</span>
            <div className="end row">
            {s.other_version && (
              <button disabled={blocked} onClick={() => swap(s.name)} aria-label={`${VERSION[s.other_version]} ${s.name}.csv`}>
                {VERSION[s.other_version]}
              </button>
            )}
            <DescribeLink id={`seed.${s.name}`} name={`${s.name}.csv`} />
            <button disabled={blocked} onClick={() => setAsking(s.name)} aria-label={`Delete ${s.name}.csv`}>Delete</button>
            </div>
            </div>
            {asking === s.name && (
              <ConfirmDelete what="seed" name={`${s.name}.csv`} usedBy={s.used_by} disabled={blocked}
                onDelete={(dropTable) => remove(s.name, dropTable)} onClose={() => setAsking(null)} />
            )}
          </li>
        ))}
      </ul>
      {deleted.length > 0 && (
        <details className="deleted">
          <summary>Deleted seeds</summary>
          <ul className="seeds">
            {deleted.map((name) => (
              <li className="row" key={name}>
                {name}.csv <button disabled={blocked} onClick={() => restore(name)} aria-label={`Bring back ${name}.csv`}>Bring back</button>
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  )
}

const VERSION = { undo: 'Undo replace', redo: 'Redo replace' }

const size = (bytes) => (bytes < 1024 ? `${bytes} B` : bytes < 1048576 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1048576).toFixed(1)} MB`)
