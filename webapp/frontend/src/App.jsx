import { useCallback, useEffect, useState } from 'react'
import { api, startBuild } from './api.js'
import Seeds from './Seeds.jsx'
import DatabaseTables from './DatabaseTables.jsx'
import Builder from './Builder.jsx'
import Lineage from './Lineage.jsx'
import PostgresBuild from './PostgresBuild.jsx'
import Publish from './Publish.jsx'
import Results from './Results.jsx'

export default function App() {
  const [project, setProject] = useState(null)
  const [rebuild, setRebuild] = useState(false)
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

  async function build(fullRefresh) {
    setError('')
    try {
      setRun(await startBuild(fullRefresh))
      setRebuild(false)
    } catch (e) {
      setError(e.message)
    }
  }

  return (
    <main>
      <h1>{project?.title ?? 'dbt Studio'}</h1>
      {error && <p className="notice bad" role="alert">{error}</p>}

      <section>
        <h2>Seeds</h2>
        {project && <Seeds seeds={project.seeds} deleted={project.deleted_seeds} disabled={running} onSaved={() => setChanges((n) => n + 1)} />}
      </section>

      <section>
        <h2>Database tables</h2>
        {project && (
          <DatabaseTables connection={project.postgres} tables={project.database_tables} disabled={running} onChanged={() => setChanges((n) => n + 1)} />
        )}
      </section>

      <section>
        <h2>Build</h2>
        <div className="row">
          <button className="primary" disabled={running} onClick={() => build(rebuild)}>
            {building ? 'Building…' : 'Run dbt build'}
          </button>
          <label>
            <input type="checkbox" checked={rebuild} disabled={running} onChange={(e) => setRebuild(e.target.checked)} />
            Rebuild from scratch
          </label>
        </div>
        <p className="muted">
          Rebuilding recreates every seed and incremental table. Choose it when a CSV’s columns have changed. History
          kept only in incremental tables will be lost.
        </p>
      </section>

      <Builder disabled={running} onChanged={() => setChanges((n) => n + 1)} />

      {run && run.state !== 'none' && <Results key={run.started_at} run={run} onRebuild={() => build(true)} />}

      {!building && <Lineage changes={changes} results={run?.results ?? []} />}

      <Publish changes={changes} onUpdated={() => setChanges((n) => n + 1)} running={running} lastBuild={run?.state === 'done' ? run : null} />

      {project && (project.postgres || project.postgres_build.target) && (
        <PostgresBuild build={project.postgres_build} connection={project.postgres} tables={project.database_tables} run={postgresRun}
          disabled={running} onRun={setPostgresRun} onChanged={() => setChanges((n) => n + 1)} />
      )}
    </main>
  )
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
