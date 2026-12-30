import { useState } from 'react'
import { api, installCore, setUpPostgresBuild, startPostgresBuild } from './api.js'
import Results from './Results.jsx'

export default function PostgresBuild({ build, connection, tables, run, disabled, onRun, onChanged }) {
  const { target, installed } = build
  const [form, setForm] = useState(null) // where to build, while it's being typed
  const [question, setQuestion] = useState(null) // what to know before building
  const [busy, setBusy] = useState('')
  const [message, setMessage] = useState(null)
  const running = run?.state === 'running'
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

  const start = (fullRefresh) => attempt('Checking the database…', async () => {
    setQuestion(null)
    onRun(await startPostgresBuild(fullRefresh))
  })

  // Others see these tables, so say so when they wouldn't match what was reviewed on GitHub.
  const ask = () => attempt('Comparing with GitHub…', async () => {
    let doubt
    try {
      const { items, outdated } = await api('/publish')
      doubt = [
        items.length > 0 && `These changes aren’t merged on GitHub yet: ${items.map((i) => i.name).join(', ')}.`,
        outdated > 0 && 'GitHub has newer versions of some files. Click “Get latest” first to include them.',
      ].filter(Boolean).join(' ')
    } catch (e) {
      doubt = `This project couldn’t be compared with GitHub. ${e.message}`
    }
    if (doubt) setQuestion(doubt)
    else await start(false)
  })

  const save = () => attempt('Checking the login…', async () => {
    await setUpPostgresBuild(form)
    setForm(null)
    setMessage({ kind: 'good', text: 'Saved.' })
    onChanged()
  })

  const install = () => attempt('Installing dbt Core. This can take a few minutes…', async () => {
    await installCore()
    setMessage({ kind: 'good', text: 'dbt Core is installed.' })
    onChanged()
  })

  const field = (key, label, more) => (
    <label className="field">
      {label}
      <input type="text" size="36" spellCheck="false" autoComplete="off" value={form[key]} disabled={blocked}
        onChange={(e) => setForm({ ...form, [key]: e.target.value })} {...more} />
    </label>
  )

  return (
    <>
      <section>
        <h2>Build in Postgres</h2>
        <p className="muted">
          {target
            ? <>Builds your tables in the schema {target.db_schema} of {target.database} on {target.host}, for reports and other people to use. Do this after your work is merged on GitHub.</>
            : 'Put your finished tables in the Postgres database, for reports and other people to use.'}
        </p>
        {!form && !question && (
          <div className="row">
            {target && installed && <button className="primary" disabled={blocked} onClick={ask}>{running ? 'Building…' : 'Build in Postgres'}</button>}
            {target && !installed && <button className="primary" disabled={blocked} onClick={install}>Install dbt Core</button>}
            <button disabled={blocked || !connection} onClick={() => { setMessage(null); setForm({ user: target?.user ?? 'dbt_studio', password: '', db_schema: target?.db_schema ?? 'analytics' }) }}>
              {target ? 'Change' : 'Set up'}
            </button>
            {target && !installed && <span className="muted">This needs dbt Core, which is open source and takes about 420 MB.</span>}
          </div>
        )}
        {form && (
          <form onSubmit={(e) => { e.preventDefault(); save() }}>
            <p>Building in {connection.database} on {connection.host}.</p>
            {field('db_schema', 'Schema')}
            {field('user', 'User name')}
            {field('password', 'Password', { type: 'password', placeholder: 'Leave empty if it’s already saved' })}
            <p className="muted">Use a login that can only change this schema. dbt replaces tables there that have the same names as yours.</p>
            <details>
              <summary>No login yet?</summary>
              <p>Ask whoever runs the database to run this, with a long password:</p>
              <pre>{instructions(form, connection, tables)}</pre>
            </details>
            <div className="row choices">
              <button className="primary" disabled={blocked}>Save</button>
              <button type="button" onClick={() => setForm(null)}>Cancel</button>
            </div>
          </form>
        )}
        {question && (
          <div className="notice warn" role="status">
            {question}
            <div className="row">
              <button disabled={blocked} onClick={() => start(false)}>Build anyway</button>
              <button onClick={() => setQuestion(null)}>Cancel</button>
            </div>
          </div>
        )}
        {busy && <p className="muted" role="status">{busy}</p>}
        {message && <div className={`notice ${message.kind}`} role="status">{message.text}</div>}
      </section>
      {run && run.state !== 'none' && (
        <Results key={run.started_at} run={run} title="Results in Postgres" failures="/postgres-build/failures/" onRebuild={() => start(true)} />
      )}
    </>
  )
}

function instructions({ user, db_schema: schema }, connection, tables) {
  const name = (text) => `"${text.replaceAll('"', '""')}"`
  const from = [...new Set(tables.map((t) => t.name.split('.')[0]))]
  return [
    `create role ${name(user)} login password 'choose a long password';`,
    `create schema ${name(schema)} authorization ${name(user)};`,
    ...from.flatMap((s) => [
      `grant usage on schema ${name(s)} to ${name(user)};`,
      `grant select on all tables in schema ${name(s)} to ${name(user)};`,
    ]),
    `grant usage on schema ${name(schema)} to ${name(connection.user)};`,
    `alter default privileges for role ${name(user)} in schema ${name(schema)} grant select on tables to ${name(connection.user)};`,
  ].join('\n')
}
