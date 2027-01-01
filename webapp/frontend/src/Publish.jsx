import { useCallback, useEffect, useRef, useState } from 'react'
import { api, getLatest, publishChanges } from './api.js'
import Folder from './Folder.jsx'

const NOTES = {
  waiting: 'published, waiting to be merged',
  conflict: 'also changed on GitHub by someone else, so it needs combining by hand',
}

export default function Publish({ active, changes, onUpdated, running, lastBuild }) {
  const [found, setFound] = useState(null) // null while the form is closed
  const [ticked, setTicked] = useState([])
  const [title, setTitle] = useState('')
  const [agreed, setAgreed] = useState(false)
  const [who, setWho] = useState({ name: '', email: '' })
  const [done, setDone] = useState(null)
  const [updated, setUpdated] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')

  const close = () => { setFound(null); setError('') }
  useEffect(close, [changes]) // the list is out of date once a file changes

  // Looks at GitHub when this section opens, and again on coming back from merging there.
  const [github, setGithub] = useState(null)
  const [checking, setChecking] = useState(false)
  const last = useRef(0)
  const check = useCallback(async () => {
    const turn = ++last.current
    setChecking(true)
    const state = await api('/latest').catch((e) => ({ problem: e.message }))
    if (turn !== last.current) return // a newer check is on its way
    setGithub(state)
    setChecking(false)
    if (state.checked && !state.waiting.length) setDone(null) // it has been merged
  }, [])
  useEffect(() => {
    if (!active) return
    check()
    window.addEventListener('focus', check)
    return () => window.removeEventListener('focus', check)
  }, [active, changes, check])

  async function attempt(label, work) {
    setBusy(label)
    setError('')
    setUpdated(null)
    try {
      await work()
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy('')
    }
  }

  const review = () => attempt('Looking for changes…', async () => {
    const status = await api('/publish')
    setDone(null)
    setAgreed(false)
    setTicked(status.items.filter((i) => i.state === 'ready').map((i) => i.id))
    setFound(status)
  })

  const send = () => attempt('Publishing…', async () => {
    setDone(await publishChanges({ title, items: ticked, version: found.version, ...who }))
    setFound(null)
    setTitle('')
    check()
  })

  const update = (change) => attempt('Getting the latest version…', async () => {
    const result = await getLatest(change)
    setUpdated(describe(result, change))
    setFound(null)
    setGithub(null) // what it said is no longer true
    if (result.updated) onUpdated()
    else check()
  })

  const seeds = found?.items.filter((i) => i.kind === 'seed' && i.action !== 'deleted' && ticked.includes(i.id)) ?? []
  const unnamed = found?.needs_name && !(who.name.trim() && who.email.trim())
  const ready = ticked.length > 0 && title.trim().length >= 3 && (seeds.length === 0 || agreed) && !unnamed

  return (
    <section>
      <h2>Publish</h2>
      <p className="muted">Send your work to GitHub, where it’s tested and can be reviewed before it goes live.</p>
      <Folder state={github} checking={checking} disabled={running || Boolean(busy)} onLatest={() => update(false)} onSwitch={() => update(true)} />
      {!found && (
        <div className="row">
          <button disabled={running || Boolean(busy)} onClick={review}>Review and publish</button>
        </div>
      )}
      {busy && !found && <p className="muted" role="status">{busy}</p>}

      {found && found.outdated > 0 && (
        <p className="muted">GitHub has newer versions of {found.outdated} {found.outdated === 1 ? 'item' : 'items'} you haven’t changed. Publishing won’t affect them. Use “Get latest” to bring them here.</p>
      )}
      {found && found.items.length === 0 && (
        <>
          <p>There’s nothing to publish. Everything here is already on GitHub.</p>
          <button onClick={close}>Close</button>
        </>
      )}
      {found && found.items.length > 0 && (
        <fieldset disabled={running || Boolean(busy)}>
          <p>Choose what to send to <strong>{found.repository}</strong>:</p>
          <ul className="seeds">
            {found.items.map((i) => (
              <li key={i.id}>
                <label>
                  <input
                    type="checkbox" disabled={i.state === 'conflict'} checked={ticked.includes(i.id)}
                    onChange={(e) => { setAgreed(false); setTicked(e.target.checked ? [...ticked, i.id] : ticked.filter((id) => id !== i.id)) }}
                  /> {i.name} <span>{i.kind === 'file' ? '' : `${i.kind}, `}{i.action}{NOTES[i.state] ? `, ${NOTES[i.state]}` : ''}</span>
                </label>
              </li>
            ))}
          </ul>
          <label className="field">
            Describe the change
            <input type="text" size="50" maxLength="100" value={title} onChange={(e) => setTitle(e.target.value)} />
          </label>
          {found.needs_name && (
            <>
              <p className="muted">These are shown with your changes, to anyone who can see the repository.</p>
              <label className="field">Your name <input type="text" value={who.name} onChange={(e) => setWho({ ...who, name: e.target.value })} /></label>
              <label className="field">Your email address <input type="text" value={who.email} onChange={(e) => setWho({ ...who, email: e.target.value })} /></label>
            </>
          )}
          {seeds.length > 0 && (
            <div className="notice warn">
              This uploads every row of {seeds.map((i) => i.name).join(', ')}. Anyone who can see the repository can read
              it, and it stays in the history even if you delete it later.
              <div className="row">
                <label><input type="checkbox" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} /> This data is OK to share</label>
              </div>
            </div>
          )}
          {lastBuild && !lastBuild.ok && <p className="warn">Your last build had problems, so GitHub’s checks will probably fail too.</p>}
          <div className="row">
            <button className="primary" disabled={!ready} onClick={send}>{busy === 'Publishing…' ? busy : 'Publish'}</button>
            <button onClick={close}>Cancel</button>
          </div>
        </fieldset>
      )}

      {error && <p className="notice bad" role="alert">{error}</p>}
      {updated && <p className="notice good" role="status">{updated}</p>}
      {done && (
        <div className="notice good" role="status">
          Sent to GitHub. {done.url ? 'One step left: open the page below and click “Create pull request”.' : `Your work is on the branch ${done.branch}.`}
          {' '}After it’s merged, come back here to get the latest version.
          {done.url && <div className="row"><a href={done.url} target="_blank" rel="noreferrer">Open the pull request page</a></div>}
        </div>
      )}
    </section>
  )
}

function describe({ updated, kept, restart, branch }, switched) {
  const files = (n) => `${n} ${n === 1 ? 'file' : 'files'}`
  return [
    switched && `Switched to “${branch}”.`,
    updated > 0 && `Updated ${files(updated)} from GitHub.`,
    kept > 0 && `Kept your newer changes in ${files(kept)}.`,
    restart ? 'dbt Studio itself was updated, so close its window and start it again.' : updated > 0 && 'Run a build to update your tables.',
  ].filter(Boolean).join(' ')
}
