import { useState } from 'react'
import DescribeLink from './DescribeLink.jsx'
import { addTable, api, connectPostgres, forgetPostgres, refreshTable, removeTable } from './api.js'

const LIMITS = [[10000, '10,000 rows'], [100000, '100,000 rows'], [1000000, '1,000,000 rows'], ['', 'All rows']]
const EMPTY = { host: '', port: '5432', database: '', user: '', password: '', encrypt: true }

export default function DatabaseTables({ connection, tables, disabled, onChanged }) {
  const [form, setForm] = useState(null) // the login being typed
  const [found, setFound] = useState(null) // the tables to choose from
  const [chosen, setChosen] = useState([])
  const [search, setSearch] = useState('')
  const [limit, setLimit] = useState('100000')
  const [removing, setRemoving] = useState(null)
  const [busy, setBusy] = useState('')
  const [message, setMessage] = useState(null)
  const blocked = disabled || Boolean(busy)

  async function attempt(doing, work) {
    setBusy(doing)
    setMessage(null)
    try {
      await work()
    } catch (e) {
      setMessage({ kind: 'bad', text: e.message })
    } finally {
      setBusy('')
    }
  }

  const choose = () => attempt('Reading the list of tables…', async () => {
    setChosen([])
    setSearch('')
    setFound(await api('/postgres/tables'))
  })

  const connect = () => attempt('Connecting…', async () => {
    const result = await connectPostgres({ ...form, port: Number(form.port) || 0 })
    setForm(null)
    setFound(null)
    const notes = [
      result.can_write && 'This login can also change data. dbt Studio only reads, but a login that can only read is safer.',
      !result.remembered && 'This computer has no password store, so you’ll need to enter the password again after a restart.',
    ].filter(Boolean)
    setMessage({ kind: notes.length ? 'warn' : 'good', text: ['Connected.', ...notes].join(' ') })
    onChanged()
  })

  const disconnect = () => attempt('Disconnecting…', async () => {
    await forgetPostgres()
    setForm(null)
    setFound(null)
    setMessage({ kind: 'good', text: 'Disconnected, and the saved password was removed. The copies are still here.' })
    onChanged()
  })

  const copyChosen = () => attempt('Copying…', async () => {
    const done = []
    try {
      for (const t of chosen) {
        setBusy(`Copying ${t.schema}.${t.name} (${done.length + 1} of ${chosen.length})…`)
        done.push(await addTable(t, limit ? Number(limit) : null))
      }
      setFound(null)
      const cut = done.filter((t) => t.partial).map((t) => t.name)
      setMessage({
        kind: cut.length ? 'warn' : 'good',
        text: `Copied ${done.map((t) => t.name).join(', ')}. In Models, click New model to start from ${done.length === 1 ? 'it' : 'them'}.` +
          (cut.length ? ` Only part of ${cut.join(', ')} was copied, so totals here will differ from production.` : ''),
      })
    } finally {
      // Keep what's left ticked, so it can be tried again.
      setChosen(chosen.slice(done.length))
      if (done.length) onChanged()
    }
  })

  const refresh = (t) => attempt(`Copying ${t.name}…`, async () => {
    const copy = await refreshTable(t.name, t.copy ? t.copy.limit : 100000)
    setMessage({ kind: 'good', text: `Copied ${describe(copy)} of ${copy.name}. Run a build to update your tables.` })
    onChanged()
  })

  const remove = (name) => attempt('Removing…', async () => {
    setRemoving(null)
    await removeTable(name)
    setMessage({ kind: 'good', text: `Removed ${name} from the project, with its copy. The table in Postgres is unchanged.` })
    onChanged()
  })

  const field = (key, label, more) => (
    <label className="field">
      {label}
      <input type="text" size="36" spellCheck="false" autoComplete="off" value={form[key]} disabled={blocked}
        onChange={(e) => setForm({ ...form, [key]: e.target.value, ...(key === 'host' ? fromAddress(e.target.value) : {}) })} {...more} />
    </label>
  )
  const key = (t) => `${t.schema}.${t.name}`
  const matching = found?.filter((t) => key(t).toLowerCase().includes(search.trim().toLowerCase())) ?? []

  return (
    <>
      <p className="muted">
        {connection
          ? <>Connected to {connection.database} on {connection.host} as {connection.user}. dbt Studio only reads from it.</>
          : 'Start from tables in a Postgres database. They’re copied to this computer, and the database is never changed.'}
      </p>
      {!form && !found && (
        <div className="row">
          {connection && <button disabled={blocked} onClick={choose}>Add tables</button>}
          <button disabled={blocked} onClick={() => { setMessage(null); setForm(connection ? { ...EMPTY, ...connection, port: String(connection.port) } : EMPTY) }}>
            {connection ? 'Change connection' : 'Connect to Postgres'}
          </button>
        </div>
      )}

      {form && (
        <form onSubmit={(e) => { e.preventDefault(); connect() }}>
          {field('host', 'Server, or a whole postgres:// address')}
          {field('port', 'Port', { size: 8, inputMode: 'numeric' })}
          {field('database', 'Database')}
          {field('user', 'User name')}
          {field('password', 'Password', { type: 'password', placeholder: connection ? 'Leave empty to keep the saved one' : '' })}
          <label>
            <input type="checkbox" checked={form.encrypt} disabled={blocked} onChange={(e) => setForm({ ...form, encrypt: e.target.checked })} />
            {' '}Require encryption (not used for a database on this computer)
          </label>
          <p className="muted">
            Use a login that can only read. The password is kept in this computer’s password store, never in the project or on GitHub.
          </p>
          <div className="row">
            <button className="primary" disabled={blocked}>Connect</button>
            <button type="button" onClick={() => setForm(null)}>Cancel</button>
            {connection && <button type="button" disabled={blocked} onClick={disconnect}>Disconnect</button>}
          </div>
        </form>
      )}

      {found && (
        <div>
          {found.length > 10 && (
            <label className="field">Find a table <input type="text" value={search} onChange={(e) => setSearch(e.target.value)} /></label>
          )}
          {found.length === 0 && <p>This login can’t read any tables. Ask whoever runs the database for access.</p>}
          <ul className="seeds pick">
            {matching.map((t) => (
              <li key={key(t)}>
                <label>
                  <input type="checkbox" disabled={t.added || blocked} checked={t.added || chosen.some((c) => key(c) === key(t))}
                    onChange={(e) => setChosen(e.target.checked ? [...chosen, t] : chosen.filter((c) => key(c) !== key(t)))} />
                  {' '}{key(t)} <span>{t.added ? 'already added' : t.view ? 'view' : t.rows == null ? '' : `about ${t.rows.toLocaleString()} rows`}</span>
                </label>
              </li>
            ))}
          </ul>
          <div className="row">
            <label>
              Copy up to <select value={limit} disabled={blocked} onChange={(e) => setLimit(e.target.value)}>
                {LIMITS.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
              </select> from each
            </label>
          </div>
          <div className="row choices">
            <button className="primary" disabled={blocked || !chosen.length} onClick={copyChosen}>Copy {chosen.length === 1 ? 'table' : 'tables'}</button>
            <button disabled={Boolean(busy)} onClick={() => setFound(null)}>Cancel</button>
          </div>
        </div>
      )}
      {busy && <p className="muted" role="status">{busy}</p>}
      {message && <div className={`notice ${message.kind}`} role="status">{message.text}</div>}
      <ul className="seeds">
        {tables.map((t) => (
          <li key={t.name}>
            <div className="row" role="group" aria-label={t.name}>
              {t.name} <span>{t.copy ? `${describe(t.copy)}, copied ${when(t.copy.copied_at)}` : 'no copy on this computer yet'}</span>
              <div className="end row">
                <button disabled={blocked || !connection} onClick={() => refresh(t)}>{t.copy ? 'Refresh copy' : 'Get copy'}</button>
                <DescribeLink id={`source.${t.name}`} name={t.name} />
                <button disabled={blocked} onClick={() => setRemoving(t.name)}>Remove</button>
              </div>
            </div>
            {removing === t.name && (
              <div className="notice warn" role="status">
                {t.used_by.length
                  ? `${t.name} can’t be removed because it’s used by ${t.used_by.join(', ')}.`
                  : `Remove ${t.name} from this project? The table in Postgres stays as it is.`}
                <div className="row">
                  {t.used_by.length === 0 && <button disabled={blocked} onClick={() => remove(t.name)}>Remove table</button>}
                  <button onClick={() => setRemoving(null)}>{t.used_by.length ? 'OK' : 'Keep it'}</button>
                </div>
              </div>
            )}
          </li>
        ))}
      </ul>
    </>
  )
}

const describe = (copy) =>
  `${copy.partial ? 'the first ' : ''}${copy.rows.toLocaleString()} ${copy.rows === 1 ? 'row' : 'rows'}`

const when = (time) => new Date(time).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })

/** Someone may paste postgres://user:password@host:5432/database. */
function fromAddress(text) {
  if (!/^postgres(ql)?:\/\/\S+@\S+\/\S+/i.test(text.trim())) return {}
  try {
    const url = new URL(text.trim())
    return {
      host: url.hostname, port: url.port || '5432', database: decodeURIComponent(url.pathname.slice(1)),
      user: decodeURIComponent(url.username), password: decodeURIComponent(url.password),
    }
  } catch {
    return {}
  }
}
