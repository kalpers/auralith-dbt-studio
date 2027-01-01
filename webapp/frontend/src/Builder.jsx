import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import { api, createModel, deleteModel, previewModel, swapModel, updateModel } from './api.js'
import Calculations, { resultKind, uses } from './Calculations.jsx'
import Filters from './Filters.jsx'
import ModelList from './ModelList.jsx'
import TableView, { Rows } from './TableView.jsx'

const FAILURES = {
  not_null: (n) => `${n.toLocaleString()} ${n === 1 ? 'row is' : 'rows are'} blank`,
  unique: (n) => `${n.toLocaleString()} ${n === 1 ? 'value is' : 'values are'} repeated`,
  accepted: (n) => `${n.toLocaleString()} ${n === 1 ? 'value is' : 'values are'} not on the list`,
}
const BLANK = { keep: true, trim: false, case: '', not_null: false, unique: false, accepted: false, values: '', total: '', period: '', decimals: null }
const CHECKS = { not_null: 'No blanks', unique: 'No duplicates', accepted: 'Only these values' }

export default function Builder({ changes, disabled, onChanged, onCount }) {
  const [tables, setTables] = useState(null) // null while the form is closed
  const [source, setSource] = useState('')
  const [name, setName] = useState('')
  const [columns, setColumns] = useState([])
  const [join, setJoin] = useState(null) // { source, left, right, keep }
  const [calcs, setCalcs] = useState([]) // each has a column too, with table "calc" and its ID as the source
  const [totals, setTotals] = useState([]) // the same, worked out from a summary's totals, with table "total"
  const lastId = useRef(0) // never used twice, or a new one would take over an old one's description
  const [filters, setFilters] = useState([])
  const [summary, setSummary] = useState(false)
  const [countName, setCountName] = useState(null) // null when rows aren't counted
  const [preview, setPreview] = useState(null)
  const [message, setMessage] = useState(null)
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState(null)
  const [editing, setEditing] = useState(null) // the saved model being changed
  const [tab, setTab] = useState('tables')
  const [viewing, setViewing] = useState(null) // a built model, beside the list
  const side = useRef(null)
  const blocked = disabled || busy

  const loadSaved = useCallback(
    () => api('/models').then(setSaved).catch((e) => setMessage({ kind: 'bad', text: e.message })),
    [],
  )
  useEffect(() => { loadSaved() }, [loadSaved, disabled, changes]) // again after each build
  useEffect(() => setViewing(null), [disabled, changes]) // its rows may have changed
  useEffect(() => { if (saved) onCount(saved.models.length) }, [saved, onCount])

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
    setTab('tables')
    setTables(found)
  })

  const edit = (model) => attempt(async () => {
    const [found, choices] = await Promise.all([api('/sources'), api(`/models/${encodeURIComponent(model.name)}`)])
    const saved = new Map(choices.columns.map((c) => [`${c.table} ${c.source}`, c]))
    const restore = async (id, table) => (await load(id, table)).map((c) => {
      const before = saved.get(`${table} ${c.source}`)
      saved.delete(`${table} ${c.source}`)
      return before
        ? { ...c, ...before, accepted: before.accepted !== null, values: (before.accepted ?? []).join('\n') }
        : { ...c, keep: false }
    })
    const main = await restore(choices.source, 'main')
    const other = choices.join ? await restore(choices.join.source, 'join') : []
    const present = [...main, ...other]
    const both = [...choices.calculations, ...choices.totals]
    const kept = []
    for (const calc of both) {
      const own = choices.totals.includes(calc) ? 'total' : 'calc'
      if (!uses(calc).every((u) => u.table === 'count' || present.some((c) => c.table === u.table && c.source === u.column))) continue
      kept.push(calc)
      const before = saved.get(`${own} ${calc.id}`)
      saved.delete(`${own} ${calc.id}`)
      const column = calcColumn(calc, own)
      present.push(before ? { ...column, ...before, accepted: before.accepted !== null, values: (before.accepted ?? []).join('\n') } : { ...column, keep: false })
    }
    choose(choices.source, present, choices.join)
    setCalcs(choices.calculations.filter((c) => kept.includes(c)))
    setTotals(choices.totals.filter((c) => kept.includes(c)))
    lastId.current = Math.max(0, ...both.map((c) => Number(c.id.slice(1)) || 0))
    const [usable, lost] = [true, false].map((wanted) =>
      choices.filters.filter((f) => present.some((c) => c.table === f.table && c.source === f.column) === wanted))
    setFilters(usable)
    setSummary(choices.summary)
    setCountName(choices.count_name)
    setName(choices.name)
    setEditing(model)
    setTab('columns')
    setTables(found.filter((t) => t.name !== model.name))
    const titles = new Map(both.map((c) => [c.id, c.name]))
    const dropped = both.filter((c) => !kept.includes(c)).map((c) => c.id)
    const missing = [...[...saved.values()].map((c) => c.source), ...lost.map((f) => f.column), ...dropped]
    const gone = [...new Set(missing.map((c) => titles.get(c) ?? c))]
    if (gone.length) {
      setMessage({ kind: 'warn', text: `No longer in the table, so left out: ${gone.join(', ')}.${lost.length ? ' Check the filters.' : ''}` })
      return
    }
    // Nothing has changed yet, so what was saved is what the form holds.
    setPreview(await previewModel({ ...choices, editing: true }))
  })

  const view = (model) => attempt(async () => {
    setViewing(null)
    setViewing({ id: model.id, ...(await api(`/preview/${encodeURIComponent(model.id)}`)) })
  })

  const remove = (model, dropTable) => attempt(async () => {
    const result = await deleteModel(model.name, dropTable)
    setMessage({ kind: 'good', text: `Deleted ${result.name}${result.table_removed ? ' and its table' : ''}.` })
    onChanged()
  })

  const swap = (which) => attempt(async () => {
    const result = await swapModel(which)
    const text = { undo: 'Put back the previous', redo: 'Put back the newer', restore: 'Brought back' }[result.action]
    setMessage({ kind: 'good', text: `${text} ${result.name}${result.action === 'restore' ? '' : ' model'}. Run a build to update the table.` })
    onChanged()
  })

  function choose(id, found = [], joined = null) {
    setSource(id)
    setColumns(found)
    setJoin(joined)
    setCalcs([])
    setTotals([])
    setFilters([])
    setSummary(false)
    setCountName(null)
    setPreview(null)
  }

  const load = async (id, table) =>
    (await api(`/sources/${encodeURIComponent(id)}`)).map((c) => ({ ...BLANK, ...c, tidy: c.name, table }))

  const combine = (id) => attempt(async () => {
    // Calculations that use the other table go with it, and so do those that use them.
    const stay = []
    const remains = (table, source) => ['main', 'count'].includes(table) || (table !== 'join' && stay.some((c) => c.id === source))
    for (const calc of [...calcs, ...totals]) if (uses(calc).every((u) => remains(u.table, u.column))) stay.push(calc)
    const main = columns.filter((c) => c.table === 'main')
    const worked = columns.filter((c) => ['calc', 'total'].includes(c.table) && remains(c.table, c.source))
    setPreview(null)
    setJoin(null)
    setCalcs(calcs.filter((c) => stay.includes(c)))
    setTotals(totals.filter((c) => stay.includes(c)))
    setFilters(filters.filter((f) => remains(f.table, f.column)))
    setColumns([...main, ...worked])
    const left = [...calcs, ...totals].filter((c) => !stay.includes(c)).map((c) => c.name || 'one without a name')
    if (left.length) setMessage({ kind: 'warn', text: `Removed the calculations that used the other table: ${left.join(', ')}.` })
    if (!id) return
    const other = shortName(id)
    const found = await load(id, 'join')
    const match = guessMatch(main, found, other)
    const taken = new Set([...main, ...worked].map((c) => c.name.toLowerCase()))
    setJoin({ source: id, ...match, keep: 'all' })
    setColumns([...main, ...found.map((c) => {
      const base = taken.has(c.name.toLowerCase()) ? `${other.toLowerCase()}_${c.name}` : c.name
      let unique = base
      for (let n = 2; taken.has(unique.toLowerCase()); n++) unique = `${base}_${n}`
      taken.add(unique.toLowerCase())
      // The matching column would only repeat the one in the first table.
      return { ...c, name: unique, tidy: unique, keep: !summary && c.source !== match.right }
    }), ...worked])
  })

  function summarize(on) {
    setSummary(on)
    setCountName(on ? 'row_count' : null)
    // Start a summary from nothing: a column left in by accident would stop rows being grouped together.
    setMessage(totals.length ? { kind: 'warn', text: `Removed the calculations from totals: ${totals.map((c) => c.name || 'one without a name').join(', ')}.` } : null)
    setTotals([])
    setColumns(columns.filter((c) => c.table !== 'total').map((c) => ({ ...c, name: c.tidy ?? c.name, keep: !on, total: '', period: '' })))
    setPreview(null)
  }

  const tableName = (id) => tables.find((t) => t.id === id)?.name ?? ''
  // Fit to use in a new name: sales.order lines becomes order_lines.
  const shortName = (id) => tableName(id).split('.').pop().replace(/\W+/g, '_')
  const changeJoin = (values) => { setJoin({ ...join, ...values }); setPreview(null) }

  const title = (c) => (['calc', 'total'].includes(c.table) ? c.tidy || 'Calculation without a name' : c.source)
  const label = (c) => (c.table === 'join' ? `${tableName(join.source)}: ${c.source}` : title(c))

  function changeCalcs(own, changed) {
    setMessage(null)
    const set = own === 'calc' ? setCalcs : setTotals
    set(changed)
    const changedColumns = changed.map((calc) => {
      const old = columns.find((c) => c.table === own && c.source === calc.id)
      const made = { ...(old ?? calcColumn(calc, own)), tidy: calc.name }
      if (!old) return summary ? { ...made, ...used(made, firstUse(made)) } : made
      // The column takes on the new name, unless it was given another one.
      const automatic = (c) => (summary && c.keep ? used(c, c.period ? `:${c.period}` : c.total).name : c.tidy)
      return old.name === automatic(old) ? { ...made, name: automatic(made) } : made
    })
    const rest = columns.filter((c) => c.table !== own)
    setColumns(own === 'calc'
      ? [...rest.filter((c) => c.table !== 'total'), ...changedColumns, ...rest.filter((c) => c.table === 'total')]
      : [...rest, ...changedColumns])
    setPreview(null)
  }

  function removeCalc(own, calc) {
    const by = [...calcs, ...totals].filter((c) => uses(c).some((u) => u.table === own && u.column === calc.id)).map((c) => c.name || 'another calculation')
    if (filters.some((f) => f.table === own && f.column === calc.id)) by.push('a filter')
    if (by.length) {
      setMessage({ kind: 'warn', text: `${calc.name || 'That calculation'} is used by ${by.join(' and ')}, so it can't be removed yet.` })
      return
    }
    changeCalcs(own, (own === 'calc' ? calcs : totals).filter((c) => c.id !== calc.id))
  }

  const totalColumns = () => [
    ...columns.filter((c) => c.keep && c.total && (c.kind === 'number' || c.total === 'distinct')).map((c) => ({ ...c, kind: 'number' })),
    ...(countName === null ? [] : [{ table: 'count', source: 'rows', name: countName, kind: 'number' }]),
    ...columns.filter((c) => c.table === 'total'),
  ]

  const pick = (id) => attempt(async () => {
    choose('')
    if (!id) return
    choose(id, await load(id, 'main'))
    if (!editing) setName(`${shortName(id).replace(/^stg_/i, '')}_clean`)
  })

  // Any change makes the preview out of date, and only a previewed model can be saved.
  function change(index, values) {
    setColumns(columns.map((c, i) => (i === index ? { ...c, ...values } : c)))
    setPreview(null)
  }

  const model = () => ({
    source,
    editing: editing !== null,
    join,
    calculations: calcs.map((c) => ({ ...c, name: c.name.trim() })),
    totals: totals.map((c) => ({ ...c, name: c.name.trim() })),
    filters: filters.map(({ table, column, op, value }) => ({ table, column, op, value })),
    summary,
    count_name: summary && countName !== null ? countName.trim() : null,
    name: name.trim(),
    columns: columns.filter((c) => c.keep).map((c) => ({
      table: c.table, source: c.source, name: c.name.trim(), trim: c.trim, case: c.case, not_null: c.not_null, unique: c.unique,
      total: summary ? c.total : '', period: summary ? c.period : '',
      accepted: c.accepted ? c.values.split('\n') : null, decimals: canRound(c, summary) ? c.decimals : null,
    })),
  })

  // On a narrow window the preview isn't beside the form, so bring it into view.
  const look = () => attempt(async () => {
    setPreview(await previewModel(model()))
    side.current?.scrollIntoView({ block: 'nearest' })
  })

  const save = () => attempt(async () => {
    const result = await (editing ? updateModel : createModel)(model())
    setTables(null)
    setMessage({ kind: 'good', text: `Saved ${result.files.join(' and ')}. Run a build to ${editing ? 'update' : 'create'} the table.` })
    onChanged()
  })

  const tabs = [
    ['tables', 'Tables', join ? 2 : 1],
    ['columns', 'Columns', columns.filter((c) => c.keep).length + (countName === null ? 0 : 1)],
    ['calculations', 'Calculations', calcs.length + totals.length],
    ['filters', 'Filters', filters.length],
  ]

  const note = message && <p className={`notice ${message.kind}`} role="status">{message.text}</p>

  if (!tables) {
    return (
      <section className={viewing ? 'fill split even' : ''}>
        <div className="pane">
        <h2>Models</h2>
        <p className="muted">Make a tidied copy of a table, or combine two: pick columns, clean them up and add checks.</p>
        <button disabled={blocked} onClick={open}>New model</button>
        {note}
        {saved && <ModelList saved={saved} disabled={blocked} viewing={viewing?.id} onView={view} onEdit={edit} onDelete={remove} onSwap={swap} />}
        </div>
        {viewing && <TableView key={viewing.id} table={viewing} onClose={() => setViewing(null)} />}
      </section>
    )
  }

  return (
    <section className="fill">
      <h2>{editing ? `Edit ${editing.name}` : 'New model'}</h2>
      {editing?.used_by.length > 0 && (
        <p className="muted">Used by {editing.used_by.join(', ')}. Renaming or removing a column here may break {editing.used_by.length === 1 ? 'it' : 'them'}.</p>
      )}
      {source && (
        <nav className="tabs" aria-label="Parts of the model">
          {tabs.map(([id, text, count]) => (
            <button key={id} aria-current={tab === id ? 'true' : undefined} onClick={() => setTab(id)}>{text}{count > 0 && <span> {count}</span>}</button>
          ))}
        </nav>
      )}
      <div className="split">
        <fieldset className="pane" disabled={blocked} key={tab}>
          {tab === 'tables' && (
            <>
              <div className="fields">
                <label className="field">
                  Start from
                  <select value={source} onChange={(e) => pick(e.target.value)}>
                    <option value="">Choose a table</option>
                    {tables.map((t) => <option key={t.id} value={t.id}>{t.name} ({t.type})</option>)}
                  </select>
                </label>
                {source && !editing && (
                  <label className="field">
                    Model name
                    <input type="text" value={name} onChange={(e) => { setName(e.target.value); setPreview(null) }} />
                  </label>
                )}
              </div>
              {source && (
                <div className="fields">
                  <label className="field">
                    Combine with
                    <select value={join?.source ?? ''} onChange={(e) => combine(e.target.value)}>
                      <option value="">No other table</option>
                      {tables.filter((t) => t.id !== source).map((t) => <option key={t.id} value={t.id}>{t.name} ({t.type})</option>)}
                    </select>
                  </label>
                </div>
              )}
              {join && (
                <>
                  <p className="muted">Choose the column that holds the same thing in both tables, such as a customer number.</p>
                  <div className="fields">
                    {[['left', 'main', source], ['right', 'join', join.source]].map(([side, table, id]) => (
                      <label className="field" key={side}>
                        {side === 'left' ? 'Match' : 'with'} {tableName(id)}
                        <select value={join[side]} onChange={(e) => changeJoin({ [side]: e.target.value })}>
                          <option value="">Choose a column</option>
                          {columns.filter((c) => c.table === table).map((c) => <option key={c.source}>{c.source}</option>)}
                        </select>
                      </label>
                    ))}
                  </div>
                  <label className="field">
                    Rows in {tableName(source)} without a match
                    <select value={join.keep} onChange={(e) => changeJoin({ keep: e.target.value })}>
                      <option value="all">Keep them, with blanks</option>
                      <option value="matching">Leave them out</option>
                    </select>
                  </label>
                </>
              )}
            </>
          )}
          {tab === 'columns' && (
            <>
              <div className="row" role="radiogroup" aria-label="Show">
                <span>Show</span>
                {[[false, 'Every row'], [true, 'Totals for each group']].map(([on, text]) => (
                  <label key={text}><input type="radio" name="summary" checked={summary === on} onChange={() => summarize(on)} /> {text}</label>
                ))}
              </div>
              {summary && (
                <>
                  <p className="muted">
                    Tick the columns you need. “Group by” gives one row for each value, such as each customer or month. The other choices work out a figure for each group.
                  </p>
                  <div className="row">
                    <label>
                      <input type="checkbox" checked={countName !== null} onChange={(e) => { setCountName(e.target.checked ? 'row_count' : null); setPreview(null) }} /> Count the rows
                    </label>
                    {countName !== null && (
                      <label>Name <input type="text" size="18" value={countName} onChange={(e) => { setCountName(e.target.value); setPreview(null) }} /></label>
                    )}
                  </div>
                </>
              )}
              <table className="columns">
                <thead>
                  <tr>
                    <th scope="col">Column</th>
                    <th scope="col">Name</th>
                    {summary && <th scope="col">Use it to</th>}
                    <th scope="col">Clean up and check</th>
                  </tr>
                </thead>
                <tbody>
                  {columns.map((c, i) => (
                    <Fragment key={`${c.table} ${c.source}`}>
                      {(join || ['calc', 'total'].includes(c.table)) && (i === 0 || columns[i - 1].table !== c.table) && (
                        <tr><th scope="rowgroup" colSpan="4" className="table-name">{{ calc: 'Calculated', total: 'Calculated from the totals' }[c.table] ?? `From ${tableName(c.table === 'main' ? source : join.source)}`}</th></tr>
                      )}
                      <ColumnChoices column={c} summary={summary} title={title(c)} label={c.table === 'join' ? `${tableName(join.source)} ${c.source}` : title(c)} onChange={(values) => change(i, values)} />
                    </Fragment>
                  ))}
                </tbody>
              </table>
            </>
          )}
          {tab === 'calculations' && (
            <>
              <Calculations
                calcs={calcs} columns={columns.filter((c) => c.table !== 'total')} label={label} nextId={() => `c${++lastId.current}`}
                onChange={(changed) => changeCalcs('calc', changed)} onRemove={(calc) => removeCalc('calc', calc)}
              >
                <p className="muted">Work out a new column for each row, such as price × quantity.</p>
              </Calculations>
              {summary && (
                <Calculations
                  title="Calculate from the totals" own="total" kinds={['maths']}
                  calcs={totals} columns={totalColumns()} label={(c) => (c.table === 'total' ? title(c) : c.name)} nextId={() => `t${++lastId.current}`}
                  onChange={(changed) => changeCalcs('total', changed)} onRemove={(calc) => removeCalc('total', calc)}
                >
                  <p className="muted">Such as total profit ÷ total revenue. Tick the totals you need under Columns first.</p>
                </Calculations>
              )}
            </>
          )}
          {tab === 'filters' && (
            <Filters
              filters={filters} columns={columns.filter((c) => c.table !== 'total')} label={label}
              onChange={(changed) => { setFilters(changed); setPreview(null) }}
            />
          )}
        </fieldset>
        {source && (
          <div className="pane preview" ref={side} role="region" aria-label="Preview">
            <h3>Preview</h3>
            {!preview && <p className="muted">{busy ? 'Getting the rows…' : 'Click “Preview” to see the rows and check your choices here.'}</p>}
            {preview && (
              <>
          {preview.join && <JoinEffect join={preview.join} summary={preview.summary} filtered={preview.filters} />}
          {preview.filters && (
            <p className={preview.filters.after ? '' : 'warn'}>
              The filters keep {preview.filters.after.toLocaleString()} of {preview.filters.before.toLocaleString()}{preview.join ? ' combined' : ''} rows.
              {preview.filters.after ? '' : ' Check the values you entered.'}
            </p>
          )}
          {preview.summary && (
            <p>{preview.summary.before.toLocaleString()} {preview.summary.before === 1 ? 'row is' : 'rows are'} summarized into {preview.summary.after.toLocaleString()}.</p>
          )}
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
              </>
            )}
          </div>
        )}
      </div>
      {note}
      <div className="actions">
      <fieldset disabled={blocked}>
        <div className="row">
          {source && <button onClick={look}>Preview</button>}
          {source && <button className="primary" disabled={!preview} onClick={save}>{editing ? 'Save changes' : 'Save model'}</button>}
          <button onClick={() => { setTables(null); setMessage(null) }}>Cancel</button>
          {source && !preview && <span className="muted">Preview it first, then save.</span>}
        </div>
      </fieldset>
      </div>
    </section>
  )
}

const calcColumn = (calc, own) => ({ ...BLANK, table: own, source: calc.id, name: calc.name, tidy: calc.name, text: false, kind: resultKind(calc) })

// Suggest only an obvious match: the same name, or customer_id with the id of customers.
function guessMatch(main, other, name) {
  const same = main.find((m) => m.name !== 'id' && other.some((o) => o.name === m.name))
  if (same) return { left: same.source, right: other.find((o) => o.name === same.name).source }
  const id = other.find((o) => o.name === 'id')
  const table = name.toLowerCase()
  const link = id && main.find((m) => /._id$/.test(m.name) && new RegExp(`(^|_)${m.name.slice(0, -3)}(s|es)?(_|$)`).test(table))
  return link ? { left: link.source, right: id.source } : { left: '', right: '' }
}

function JoinEffect({ join: j, summary, filtered }) {
  const rows = (n, one = 'row', many = 'rows') => `${n.toLocaleString()} ${n === 1 ? one : many}`
  return (
    <>
      <p>{j.main} has {rows(j.rows)}{filtered ? ' after filtering' : ''}. {summary ? 'Combined, that makes' : 'The result has'} {rows(j.result)}.</p>
      {j.rows > 0 && !j.matched && (
        <p className="warn">Nothing matches. Check that you chose the right column in each table.</p>
      )}
      {j.unmatched > 0 && j.matched > 0 && (
        <p className="warn">
          {rows(j.unmatched, 'row has', 'rows have')} no match in {j.other}, so {j.unmatched === 1 ? 'it' : 'they'} {j.keep === 'all' ? `${j.unmatched === 1 ? 'has' : 'have'} blanks for the ${j.other} columns` : `${j.unmatched === 1 ? 'is' : 'are'} left out`}.
        </p>
      )}
      {j.repeated > 0 && (
        <p className="warn">
          {rows(j.repeated, 'row matches', 'rows match')} more than one row in {j.other}, which adds {rows(j.extra, 'extra row', 'extra rows')}.
          {summary ? `Totals and counts of ${j.main} will be too high.` : 'Totals would count the repeated rows more than once.'}
        </p>
      )}
      {j.rows > 0 && j.matched === j.rows && !j.repeated && <p className="good">Every row matches exactly once.</p>}
    </>
  )
}

// Each choice is a total, or a group with an optional period.
const USES = {
  text: [['', 'Group by'], ['distinct', 'Count different values']],
  number: [['sum', 'Total'], ['average', 'Average'], ['min', 'Smallest'], ['max', 'Largest'], ['distinct', 'Count different values'], ['', 'Group by']],
  date: [[':month', 'Group by month'], [':quarter', 'Group by quarter'], [':year', 'Group by year'], [':day', 'Group by day'], ['min', 'Earliest'], ['max', 'Latest'], ['distinct', 'Count different values']],
  boolean: [['', 'Group by'], ['distinct', 'Count different values']],
  other: [['', 'Group by'], ['distinct', 'Count different values']],
}
const PREFIX = { sum: 'total_', average: 'average_', distinct: 'number_of_' }

function used(c, use) {
  if (c.table === 'total') return { total: '', period: '', name: c.tidy }
  const [total, period = ''] = use.split(':')
  const extremes = c.kind === 'date' ? { min: 'first_', max: 'last_' } : { min: 'smallest_', max: 'largest_' }
  const prefix = total ? { ...PREFIX, ...extremes }[total] : ''
  return { total, period, name: `${prefix}${c.tidy}${period ? `_${period}` : ''}` }
}

// An ID is a number that nobody wants added up.
const firstUse = (c) => (c.kind === 'number' && /(^|_)id$/.test(c.tidy) ? '' : USES[c.kind][0][0])

const canRound = (c, summary) => c.kind === 'number' && !(summary && c.total === 'distinct')

const decimalsText = (n) => (n === 0 ? 'Whole number' : n === 1 ? '1 decimal' : `${n} decimals`)

// What's switched on for a column, so that it shows while the options are closed.
const chosen = (c, summary) => [
  c.text && c.trim && 'Trim spaces',
  c.text && { upper: 'UPPER CASE', lower: 'lower case' }[c.case],
  canRound(c, summary) && c.decimals !== null && decimalsText(c.decimals),
  ...Object.entries(CHECKS).map(([key, text]) => c[key] && text),
].filter(Boolean).join(', ')

function ColumnChoices({ column: c, summary, title, label, onChange }) {
  const [open, setOpen] = useState(false)
  const tick = (key, text) => (
    <label key={key}><input type="checkbox" checked={c[key]} onChange={(e) => onChange({ [key]: e.target.checked })} /> {text}</label>
  )
  const active = chosen(c, summary)
  return (
    <>
      <tr className={`${c.keep ? '' : 'left-out'}${c.keep && open ? ' opened' : ''}`}>
        <th scope="row">
          <label>
            <input type="checkbox" checked={c.keep} onChange={(e) => onChange({ keep: e.target.checked, ...(summary && e.target.checked ? used(c, firstUse(c)) : {}) })} /> {title}
          </label>
        </th>
        <td>{c.keep && <input type="text" size="12" aria-label={`${label}: Name`} value={c.name} onChange={(e) => onChange({ name: e.target.value })} />}</td>
        {summary && (
          <td>
            {c.keep && c.table !== 'total' && (
              <select aria-label={`${label}: Use it to`} value={c.period ? `:${c.period}` : c.total} onChange={(e) => onChange(used(c, e.target.value))}>
                {USES[c.kind].map(([use, text]) => <option key={use} value={use}>{text}</option>)}
              </select>
            )}
          </td>
        )}
        <td>
          {c.keep && (
            <button className={`options${active ? ' active' : ''}`} aria-expanded={open} aria-label={`${label}: Options${active ? `, ${active}` : ''}`} onClick={() => setOpen(!open)}>
              {active || 'Options'} <span aria-hidden="true">{open ? '▴' : '▾'}</span>
            </button>
          )}
        </td>
      </tr>
      {c.keep && open && (
        <tr>
          <td colSpan="4" className="choice-list">
            <div className="row" role="group" aria-label={`Options for ${label}`}>
              {c.text && tick('trim', 'Trim spaces')}
              {c.text && (
                <label>
                  Letters{' '}
                  <select value={c.case} onChange={(e) => onChange({ case: e.target.value })}>
                    <option value="">As they are</option>
                    <option value="upper">UPPER CASE</option>
                    <option value="lower">lower case</option>
                  </select>
                </label>
              )}
              {canRound(c, summary) && (
                <label>
                  Decimals{' '}
                  <select value={c.decimals ?? ''} onChange={(e) => onChange({ decimals: e.target.value === '' ? null : Number(e.target.value) })}>
                    <option value="">As it is</option>
                    {[0, 1, 2, 3, 4, 5, 6].map((n) => <option key={n} value={n}>{decimalsText(n)}</option>)}
                  </select>
                </label>
              )}
            </div>
            <div className="row" role="group" aria-label={`Checks for ${label}`}>
              <span className="muted">Check for</span>
              {Object.entries(CHECKS).map(([key, text]) => tick(key, text))}
            </div>
            {c.accepted && (
              <label className="field">
                Allowed values for {title}, one per line
                <textarea rows="3" value={c.values} onChange={(e) => onChange({ values: e.target.value })} />
              </label>
            )}
          </td>
        </tr>
      )}
    </>
  )
}
