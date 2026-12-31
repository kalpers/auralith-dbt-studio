import { useEffect, useState } from 'react'
import { api, saveDescription } from './api.js'

const KINDS = { seed: 'uploaded file', model: 'model', 'database table': 'database table' }

/** What each table and column holds, in people's own words. dbt's docs site shows it. */
export default function Descriptions({ chosen, changes, disabled, onChanged }) {
  const [tables, setTables] = useState(null)
  const [selected, setSelected] = useState(null)
  const [drafts, setDrafts] = useState({}) // by table: only what was typed, so looking at another table loses nothing
  const [search, setSearch] = useState('')
  const [unfinished, setUnfinished] = useState(false)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState(null)

  // The address is only followed while this section is open, so coming back shows the same table.
  useEffect(() => {
    if (!chosen) return
    setSelected(decode(chosen))
    setMessage(null)
  }, [chosen])

  useEffect(() => {
    if (disabled) return // dbt is running; look again afterwards
    let current = true
    api('/descriptions')
      .then((found) => { if (current) setTables(found) })
      .catch((e) => { if (current) setMessage({ kind: 'bad', text: e.message }) })
    return () => { current = false }
  }, [changes, disabled])

  const note = message && <p className={`notice ${message.kind}`} role="status">{message.text}</p>
  if (!tables?.length) {
    return (
      <section>
        <h2>Descriptions</h2>
        {note || <p className="muted">{disabled ? 'This comes back when the build finishes.' : tables ? 'There are no tables yet. Add a file in Data to start.' : 'Loading…'}</p>}
      </section>
    )
  }

  const table = tables.find((t) => t.id === selected)
  const draft = drafts[selected] ?? {}
  const form = table && {
    description: draft.description ?? table.description,
    tags: draft.tags ?? table.tags,
    tag: draft.tag ?? '', // still being typed
    columns: Object.fromEntries(table.columns.map((c) => [c.name, draft.columns?.[c.name] ?? c.description])),
  }
  const type = (values) => { setDrafts({ ...drafts, [selected]: { ...draft, ...values } }); setMessage(null) }
  const wanted = search.trim().toLowerCase()
  const shown = tables.filter((t) => t.name.toLowerCase().includes(wanted) && (!unfinished || !complete(t) || t.id === selected))

  async function save(e) {
    e.preventDefault()
    setBusy(true)
    setMessage(null)
    try {
      const saved = await saveDescription({
        id: table.id, description: form.description, tags: withTag(form.tags, form.tag), columns: form.columns,
      })
      setTables(tables.map((t) => (t.id === saved.id ? saved : t)))
      setDrafts(({ [saved.id]: _, ...others }) => others)
      setMessage({ kind: 'good', text: 'Saved. To share it, go to Publish.' })
      onChanged()
    } catch (problem) {
      setMessage({ kind: 'bad', text: problem.message })
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="fill">
      <h2>Descriptions</h2>
      <p className="muted">Say what each table and column holds. After you publish, anyone who can see the project or its docs site can read this.</p>
      <div className="split list">
        <div className="pane">
          <label className="field">Find a table <input type="text" value={search} onChange={(e) => setSearch(e.target.value)} /></label>
          <label><input type="checkbox" checked={unfinished} onChange={(e) => setUnfinished(e.target.checked)} /> Only show unfinished</label>
          {shown.length === 0 && <p className="muted">{wanted ? 'No tables match.' : 'Everything is described.'}</p>}
          <ul className="tables">
            {shown.map((t) => (
              <li key={t.id}>
                <a href={`#descriptions/${encodeURIComponent(t.id)}`} aria-current={t.id === selected ? 'page' : undefined}>
                  {t.name} <Progress table={t} unsaved={Boolean(drafts[t.id])} />
                </a>
              </li>
            ))}
          </ul>
        </div>
        {table ? (
          <form id="describe" className="pane preview describe" onSubmit={save} aria-label={`Describe ${table.name}`}>
            <h3>{table.name} <span className="muted">{KINDS[table.type]}</span></h3>
            {table.locked && <p className="notice warn">{table.locked}</p>}
            <fieldset disabled={Boolean(table.locked) || busy}>
              <label className="field">
                What is it?
                <textarea rows="2" value={form.description} placeholder={table.locked ? '' : 'Such as: One row for each order, without cancelled ones'}
                  onChange={(e) => type({ description: e.target.value })} />
              </label>
              <Tags tags={form.tags} typing={form.tag} known={[...new Set(tables.flatMap((t) => t.tags))]} fixed={Boolean(table.locked)} onChange={type} />
              {table.columns.length === 0
                ? <p className="muted">Its columns appear here after the next build.</p>
                : (
                  <table>
                    <thead><tr><th scope="col">Column</th><th scope="col">Description</th></tr></thead>
                    <tbody>
                      {table.columns.map((c) => (
                        <tr key={c.name}>
                          <th scope="row">{c.name}</th>
                          <td>
                            <textarea rows="1" aria-label={`Description of ${c.name}`} value={form.columns[c.name]}
                              onChange={(e) => type({ columns: { ...draft.columns, [c.name]: e.target.value } })} />
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
            </fieldset>
          </form>
        ) : (
          <div className="pane preview">
            <p className="muted">{selected ? 'That table is no longer in the project. Choose another.' : 'Choose a table to describe.'}</p>
          </div>
        )}
      </div>
      {note}
      {table && !table.locked && (
        <div className="actions row">
          <button form="describe" className="primary" disabled={disabled || busy || !drafts[selected]}>{busy ? 'Saving…' : 'Save'}</button>
          {drafts[selected] && (
            <button disabled={busy} onClick={() => { setDrafts(({ [selected]: _, ...others }) => others); setMessage(null) }}>Discard changes</button>
          )}
        </div>
      )}
    </section>
  )
}

function Progress({ table, unsaved }) {
  if (unsaved) return <span className="warn">not saved</span>
  const done = table.columns.filter((c) => c.description).length
  const text = `${done} of ${table.columns.length} columns described${table.description ? '' : ', and the table itself isn’t'}`
  return <span className={complete(table) ? 'good' : ''} title={text}>{done}/{table.columns.length}<span className="unseen"> {text}</span></span>
}

function Tags({ tags, typing, known, fixed, onChange }) {
  const add = () => { if (typing.trim()) onChange({ tags: withTag(tags, typing), tag: '' }) }
  return (
    <div className="field" role="group" aria-label="Tags">
      Tags <span className="muted">to group tables, such as sales or finance</span>
      <div className="tags">
        {tags.map((t) => (
          <span key={t} className={fixed ? 'fixed' : ''}>
            {t}{!fixed && <button type="button" aria-label={`Remove the tag ${t}`} onClick={() => onChange({ tags: tags.filter((other) => other !== t) })}>×</button>}
          </span>
        ))}
        {!fixed && (
          <input type="text" size="16" list="known-tags" aria-label="Add a tag" placeholder="Add a tag" spellCheck="false" value={typing}
            onChange={(e) => (e.target.value.endsWith(',')
              ? onChange({ tags: withTag(tags, e.target.value.slice(0, -1)), tag: '' })
              : onChange({ tag: e.target.value }))}
            onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); add() } }} />
        )}
        {!fixed && typing.trim() && <button type="button" onClick={add}>Add</button>}
        <datalist id="known-tags">{known.filter((t) => !tags.includes(t)).map((t) => <option key={t} value={t} />)}</datalist>
      </div>
    </div>
  )
}

const complete = (table) => Boolean(table.description) && table.columns.every((c) => c.description)

/** Tags can't hold spaces, so "monthly report" becomes monthly-report. */
function withTag(tags, text) {
  const tag = text.trim().replace(/\s+/g, '-')
  return !tag || tags.includes(tag) ? tags : [...tags, tag]
}

function decode(text) {
  try {
    return decodeURIComponent(text)
  } catch {
    return text
  }
}
