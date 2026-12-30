import { useCallback, useEffect, useState } from 'react'
import { api, createModel, deleteModel, previewModel, swapModel, updateModel } from './api.js'
import ModelList from './ModelList.jsx'
import { Rows } from './Results.jsx'

const FAILURES = {
  not_null: (n) => `${n.toLocaleString()} ${n === 1 ? 'row is' : 'rows are'} blank`,
  unique: (n) => `${n.toLocaleString()} ${n === 1 ? 'value is' : 'values are'} repeated`,
  accepted: (n) => `${n.toLocaleString()} ${n === 1 ? 'value is' : 'values are'} not on the list`,
}
const BLANK = { keep: true, trim: false, case: '', not_null: false, unique: false, accepted: false, values: '' }
const CHECKS = { not_null: 'No blanks', unique: 'No duplicates', accepted: 'Only these values' }

export default function Builder({ disabled }) {
  const [tables, setTables] = useState(null) // null while the form is closed
  const [source, setSource] = useState('')
  const [name, setName] = useState('')
  const [columns, setColumns] = useState([])
  const [preview, setPreview] = useState(null)
  const [message, setMessage] = useState(null)
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState(null)
  const [editing, setEditing] = useState(null) // the saved model being changed
  const blocked = disabled || busy

  const loadSaved = useCallback(
    () => api('/models').then(setSaved).catch((e) => setMessage({ kind: 'bad', text: e.message })),
    [],
  )
  useEffect(() => { loadSaved() }, [loadSaved, disabled]) // again after each build

  async function attempt(work) {
    setBusy(true)
    setMessage(null)
    try {
      await work()
    } catch (e) {
      setMessage({ kind: 'bad', text: e.message })
    } finally {
      setBusy(false)
    }
  }

  const open = () => attempt(async () => {
    const found = await api('/sources')
    if (!found.length) throw new Error('There are no tables to start from yet. Run a build first.')
    choose('')
    setEditing(null)
    setTables(found)
  })

  const edit = (model) => attempt(async () => {
    const [found, choices] = await Promise.all([api('/sources'), api(`/models/${encodeURIComponent(model.name)}`)])
    const available = await api(`/sources/${encodeURIComponent(choices.source)}`)
    const earlier = new Map(choices.columns.map((c) => [c.source, c]))
    choose(choices.source, available.map((c) => {
      const before = earlier.get(c.source)
      earlier.delete(c.source)
      return before
        ? { ...BLANK, ...c, ...before, accepted: before.accepted !== null, values: (before.accepted ?? []).join('\n') }
        : { ...BLANK, ...c, keep: false }
    }))
    setName(choices.name)
    setEditing(model)
    setTables(found.filter((t) => t.name !== model.name))
    if (earlier.size) {
      setMessage({ kind: 'warn', text: `No longer in the table, so left out: ${[...earlier.keys()].join(', ')}.` })
    }
  })

  const remove = (model, dropTable) => attempt(async () => {
    const result = await deleteModel(model.name, dropTable)
    setMessage({ kind: 'good', text: `Deleted ${result.name}${result.table_removed ? ' and its table' : ''}.` })
    loadSaved()
  })

  const swap = (which) => attempt(async () => {
    const result = await swapModel(which)
    const text = { undo: 'Put back the previous', redo: 'Put back the newer', restore: 'Brought back' }[result.action]
    setMessage({ kind: 'good', text: `${text} ${result.name}${result.action === 'restore' ? '' : ' model'}. Run a build to update the table.` })
    loadSaved()
  })

  function choose(id, found = []) {
    setSource(id)
    setColumns(found)
    setPreview(null)
  }

  const pick = (id) => attempt(async () => {
    choose('')
    if (!id) return
    const found = await api(`/sources/${encodeURIComponent(id)}`)
    choose(id, found.map((c) => ({ ...BLANK, ...c })))
    if (!editing) setName(`${tables.find((t) => t.id === id).name.replace(/^stg_/i, '')}_clean`)
  })

  // Any change makes the preview out of date, and only a previewed model can be saved.
  function change(index, values) {
    setColumns(columns.map((c, i) => (i === index ? { ...c, ...values } : c)))
    setPreview(null)
  }

  const model = () => ({
    source,
    editing: editing !== null,
    name: name.trim(),
    columns: columns.filter((c) => c.keep).map((c) => ({
      source: c.source, name: c.name.trim(), trim: c.trim, case: c.case, not_null: c.not_null, unique: c.unique,
      accepted: c.accepted ? c.values.split('\n') : null,
    })),
  })

  const save = () => attempt(async () => {
    const result = await (editing ? updateModel : createModel)(model())
    setTables(null)
    setMessage({ kind: 'good', text: `Saved ${result.files.join(' and ')}. Run a build to ${editing ? 'update' : 'create'} the table.` })
    loadSaved()
  })

  const note = message && <p className={`notice ${message.kind}`} role="status">{message.text}</p>

  if (!tables) {
    return (
      <section>
        <h2>Models</h2>
        <p className="muted">Make a tidied copy of a table: pick columns, clean them up and add checks.</p>
        {saved && <ModelList saved={saved} disabled={blocked} onEdit={edit} onDelete={remove} onSwap={swap} />}
        <button disabled={blocked} onClick={open}>New model</button>
        {note}
      </section>
    )
  }

  return (
    <section>
      <h2>{editing ? `Edit ${editing.name}` : 'New model'}</h2>
      {editing?.used_by.length > 0 && (
        <p className="muted">Used by {editing.used_by.join(', ')}. Renaming or removing a column here may break {editing.used_by.length === 1 ? 'it' : 'them'}.</p>
      )}
      <fieldset disabled={blocked}>
        <label className="field">
          Start from
          <select value={source} onChange={(e) => pick(e.target.value)}>
            <option value="">Choose a table</option>
            {tables.map((t) => <option key={t.id} value={t.id}>{t.name} ({t.type})</option>)}
          </select>
        </label>

        {source && (
          <>
            {!editing && (
              <label className="field">
                Model name
                <input type="text" value={name} onChange={(e) => { setName(e.target.value); setPreview(null) }} />
              </label>
            )}
            {columns.map((c, i) => <ColumnChoices key={c.source} column={c} onChange={(values) => change(i, values)} />)}
          </>
        )}

        <div className="row item">
          {source && <button onClick={() => attempt(async () => setPreview(await previewModel(model())))}>Preview</button>}
          {source && <button className="primary" disabled={!preview} onClick={save}>{editing ? 'Save changes' : 'Save model'}</button>}
          <button onClick={() => { setTables(null); setMessage(null) }}>Cancel</button>
          {source && !preview && <span className="muted">Preview it first, then save.</span>}
        </div>
      </fieldset>
      {note}

      {preview && (
        <div className="preview">
          <h3>Preview</h3>
          {preview.checks.map((c) => (
            <p key={`${c.column} ${c.check}`} className={c.failures ? 'warn' : 'good'}>
              {c.column}, {CHECKS[c.check].toLowerCase()}: {c.failures ? FAILURES[c.check](c.failures) : 'passes'}
            </p>
          ))}
          {preview.checks.some((c) => c.failures) && (
            <p className="muted">You can still save, but the build will report these as failures until the data is fixed.</p>
          )}
          <Rows table={preview} />
          {preview.truncated && <p className="muted">First {preview.rows.length} rows</p>}
          <details open><summary>SQL</summary><pre>{preview.sql}</pre></details>
        </div>
      )}
    </section>
  )
}

function ColumnChoices({ column: c, onChange }) {
  const tick = (key, label) => (
    <label key={key}>
      <input type="checkbox" checked={c[key]} onChange={(e) => onChange({ [key]: e.target.checked })} /> {label}
    </label>
  )
  return (
    <div className="item" role="group" aria-label={c.source}>
      <div className="row">
        <label>
          <input type="checkbox" checked={c.keep} onChange={(e) => onChange({ keep: e.target.checked })} /> <strong>{c.source}</strong>
        </label>
        {c.keep && (
          <label className="end">
            Name <input type="text" size="18" value={c.name} onChange={(e) => onChange({ name: e.target.value })} />
          </label>
        )}
      </div>
      {c.keep && c.text && (
        <div className="row choices">
          <span className="muted">Clean up</span>
          {tick('trim', 'Trim spaces')}
          <select aria-label="Letter case" value={c.case} onChange={(e) => onChange({ case: e.target.value })}>
            <option value="">Leave letters as they are</option>
            <option value="upper">UPPER CASE</option>
            <option value="lower">lower case</option>
          </select>
        </div>
      )}
      {c.keep && (
        <div className="row choices">
          <span className="muted">Check</span>
          {Object.entries(CHECKS).map(([key, label]) => tick(key, label))}
        </div>
      )}
      {c.keep && c.accepted && (
        <label className="field">
          Allowed values, one per line
          <textarea rows="3" value={c.values} onChange={(e) => onChange({ values: e.target.value })} />
        </label>
      )}
    </div>
  )
}
