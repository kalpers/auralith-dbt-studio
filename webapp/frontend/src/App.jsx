import { useCallback, useEffect, useRef, useState } from 'react'
import { api, startBuild } from './api.js'
import Seeds from './Seeds.jsx'
import DatabaseTables from './DatabaseTables.jsx'
import Builder from './Builder.jsx'
import Descriptions from './Descriptions.jsx'
import Lineage from './Lineage.jsx'
import PostgresBuild from './PostgresBuild.jsx'
import Publish from './Publish.jsx'
import Results, { describe } from './Results.jsx'

const SECTIONS = [['data', 'Data'], ['models', 'Models'], ['descriptions', 'Descriptions'], ['results', 'Results'], ['connections', 'Connections'], ['publish', 'Publish']]

export default function App() {
  const [project, setProject] = useState(null)
  const [place, go] = usePlace()
  const [models, setModels] = useState(null) // how many there are
  const [changes, setChanges] = useState(0) // goes up whenever files change, so the picture is redrawn
  const [error, setError] = useState('')
  const [run, setRun] = useRun('/build', setError)
  const [postgresRun, setPostgresRun] = useRun('/postgres-build', setError)
  const building = run?.state === 'running'
  const running = building || postgresRun?.state === 'running'

  const loadProject = useCallback(
    () => api('/project').then((found) => {
      document.title = found.title
      setProject(found)
    }).catch((e) => setError(e.message)),
    [],
  )

  useEffect(() => { loadProject() }, [loadProject, changes, running]) // what uses a seed can change

  // Show the results of a build started here, but not those of an earlier one when the page opens.
  const wasBuilding = useRef(false)
  useEffect(() => {
    if (wasBuilding.current && !building) go('results')
    wasBuilding.current = building
  }, [building, go])

  const changed = useCallback(() => setChanges((n) => n + 1), [])

  async function build(fullRefresh) {
    setError('')
    try {
      setRun(await startBuild(fullRefresh))
    } catch (e) {
      setError(e.message)
    }
  }

  const [section, tab] = place.split('/')
  const failed = run?.state === 'done' ? run.problems.filter((p) => p.level !== 'warn').length + run.results.filter((r) => r.status === 'error').length : 0
  const counts = {
    data: project && [project.seeds.length + project.database_tables.length, 'tables'],
    models: models !== null && [models, 'models'],
    results: failed > 0 && [failed, 'failed'],
  }

  return (
    <div className="app">
      <header>
        <h1>{project?.title ?? 'dbt Studio'}</h1>
        <LastBuild run={run} />
        <div className="build">
          <button className="primary" disabled={running} onClick={() => build(false)}>{building ? 'Building…' : 'Run dbt build'}</button>
          <button className="primary" popoverTarget="build-options" aria-label="More build options">▾</button>
        </div>
        <div id="build-options" popover="auto">
          <button disabled={running} popoverTarget="build-options" popoverTargetAction="hide" onClick={() => build(true)}>Rebuild from scratch</button>
          <p className="muted">
            Recreates every seed and incremental table. Choose it when a CSV’s columns have changed. History kept only in
            incremental tables will be lost.
          </p>
        </div>
      </header>

      <nav aria-label="Sections">
        {SECTIONS.map(([id, label]) => (
          <a key={id} href={`#${id}`} aria-current={section === id ? 'page' : undefined}>
            {label}
            {counts[id] && <span className={id === 'results' ? 'bad' : ''}>{counts[id][0]}<span className="unseen"> {counts[id][1]}</span></span>}
          </a>
        ))}
      </nav>

      {/* Every section stays on the page, so nothing half-finished is lost by looking at another one. */}
      <main>
        {error && <p className="notice bad" role="alert">{error}</p>}

        <div className="view" hidden={section !== 'data'}>
          <h2>Data</h2>
          <nav className="tabs" aria-label="Data">
            <a href="#data" aria-current={tab !== 'database' ? 'page' : undefined}>Files</a>
            <a href="#data/database" aria-current={tab === 'database' ? 'page' : undefined}>Database tables</a>
          </nav>
          <div hidden={tab === 'database'}>
            {project && <Seeds seeds={project.seeds} deleted={project.deleted_seeds} disabled={running} onSaved={changed} />}
          </div>
          <div hidden={tab !== 'database'}>
            {project && <DatabaseTables connection={project.postgres} tables={project.database_tables} disabled={running} onChanged={changed} />}
          </div>
        </div>

        <div className="view" hidden={section !== 'models'}>
          <Builder changes={changes} disabled={running} onChanged={changed} onCount={setModels} />
        </div>

        <div className="view" hidden={section !== 'descriptions'}>
          <Descriptions chosen={section === 'descriptions' ? tab : undefined} changes={changes} disabled={running} onChanged={changed} />
        </div>

        <div className="view" hidden={section !== 'results'}>
          {run && run.state !== 'none'
            ? <Results key={run.started_at} run={run} onRebuild={() => build(true)} />
            : <section><h2>Results</h2><p className="muted">Nothing has been built yet. Click “Run dbt build” to create your tables.</p></section>}
        </div>

        <div className="view" hidden={section !== 'connections'}>
          {building
            ? <section><h2>How tables connect</h2><p className="muted">This comes back when the build finishes.</p></section>
            : <Lineage changes={changes} results={run?.results ?? NONE} />}
        </div>

        <div className="view" hidden={section !== 'publish'}>
          <Publish active={section === 'publish'} changes={changes} onUpdated={changed} running={running} lastBuild={run?.state === 'done' ? run : null} />
          {project && (project.postgres || project.postgres_build.target) && (
            <PostgresBuild build={project.postgres_build} connection={project.postgres} tables={project.database_tables} run={postgresRun}
              disabled={running} onRun={setPostgresRun} onChanged={changed} />
          )}
        </div>
      </main>
    </div>
  )
}

const NONE = []

function LastBuild({ run }) {
  if (!run) return null
  if (run.state === 'none') return <span className="last muted" role="status">Not built yet</span>
  if (run.state === 'running') return <span className="last muted" role="status">dbt is running…</span>
  const outcome = describe(run)
  const started = new Date(run.started_at)
  const today = started.toDateString() === new Date().toDateString()
  return (
    <span className="last" role="status">
      <a className={outcome.kind} href="#results">{outcome.short}</a>{' '}
      <span className="muted">{started.toLocaleString([], today ? { timeStyle: 'short' } : { dateStyle: 'medium', timeStyle: 'short' })}</span>
    </span>
  )
}

/** The section being shown. It's kept in the address, so refreshing and the Back button work. */
function usePlace() {
  const read = () => {
    const wanted = window.location.hash.slice(1)
    return SECTIONS.some(([id]) => id === wanted.split('/')[0]) ? wanted : 'data'
  }
  const [place, setPlace] = useState(read)
  useEffect(() => {
    const follow = () => setPlace(read())
    window.addEventListener('hashchange', follow)
    return () => window.removeEventListener('hashchange', follow)
  }, [])
  const go = useCallback((to) => { window.location.hash = to }, [])
  return [place, go]
}

/** The last build, kept up to date while it runs. */
function useRun(path, setError) {
  const [run, setRun] = useState(null)
  const running = run?.state === 'running'

  useEffect(() => {
    api(path).then(setRun).catch((e) => setError(e.message))
  }, [path, setError])

  useEffect(() => {
    if (!running) return
    let timer
    let stopped = false
    const poll = async () => {
      try {
        const latest = await api(path)
        if (stopped) return
        setError('')
        setRun(latest)
        if (latest.state === 'running') timer = setTimeout(poll, 500)
      } catch (e) {
        if (stopped) return
        setError(e.message)
        timer = setTimeout(poll, 2000)
      }
    }
    timer = setTimeout(poll, 300)
    return () => {
      stopped = true
      clearTimeout(timer)
    }
  }, [running, path, setError])

  return [run, setRun]
}
