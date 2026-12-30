import { useEffect, useMemo, useState } from 'react'
import { api } from './api.js'

const WIDTH = 190
const HEIGHT = 50
const GAP_X = 60
const GAP_Y = 16

export default function Lineage({ changes, results }) {
  const [tables, setTables] = useState([])
  const [error, setError] = useState('')
  const [selected, setSelected] = useState(null)

  useEffect(() => {
    let current = true
    api('/lineage')
      .then((found) => { if (current) { setTables(found); setError('') } })
      .catch((e) => { if (current) setError(e.message) })
    return () => { current = false }
  }, [changes, results])

  const { places, lines, width, height } = useMemo(() => arrange(tables), [tables])
  if (error) return <section><h2>How tables connect</h2><p className="notice bad" role="alert">{error}</p></section>
  if (!tables.length) return <section><h2>How tables connect</h2><p className="muted">There are no tables yet. Add a file in Data to start.</p></section>

  const chosen = tables.find((t) => t.name === selected)
  const related = chosen && connected(tables, chosen.name)
  const usedBy = chosen ? tables.filter((t) => t.uses.includes(chosen.name)).map((t) => t.name) : []

  return (
    <section className="fill">
      <h2>How tables connect</h2>
      <p className="muted">Data flows from left to right. Choose a table to see what feeds it and what depends on it.</p>
      {chosen && (
        <p role="status">
          <strong>{chosen.name}</strong>{' '}
          {chosen.type === 'missing' ? 'isn’t in the project.' : chosen.uses.length ? `reads from ${list(chosen.uses)}.` : 'doesn’t read from another table.'}{' '}
          {usedBy.length ? `It feeds ${list(usedBy)}.` : 'Nothing else uses it.'}
        </p>
      )}
      <div className="scroll">
        <div className="lineage" style={{ width, height }}>
          <svg width={width} height={height} aria-hidden="true">
            {lines.map(({ from, to, points }) => (
              <path
                key={`${from} ${to}`} data-line={`${from} ${to}`} d={curve(points)}
                className={related && !(related.has(from) && related.has(to)) ? 'faded' : ''}
              />
            ))}
          </svg>
          {tables.map((t) => {
            const { x, y } = places.get(t.name)
            const status = statusOf(t, results)
            const names = [status.kind === 'bad' && 'failed', related && !related.has(t.name) && 'faded'].filter(Boolean)
            return (
              <button
                key={t.name} title={t.name} className={names.join(' ')} aria-pressed={selected === t.name}
                style={{ left: x, top: y, width: WIDTH, height: HEIGHT }}
                onClick={() => setSelected(selected === t.name ? null : t.name)}
              >
                <span>{t.name}</span>
                <span>{t.type === 'missing' ? '' : t.type}{t.type !== 'missing' && status.text ? ', ' : ''}<span className={status.kind}>{status.text}</span></span>
              </button>
            )
          })}
        </div>
      </div>
    </section>
  )
}

const list = (names) => new Intl.ListFormat('en').format(names)

function statusOf(table, results) {
  if (table.type === 'missing') return { kind: 'bad', text: 'missing' }
  if (table.type === 'database table') return { kind: '', text: '' }
  if (table.type === 'source') return { kind: '', text: 'from outside' }
  const own = results.find((r) => r.type === table.type && r.name === table.name)
  const checks = results.filter((r) => r.checks?.includes(table.name))
  if (own?.status === 'error') return { kind: 'bad', text: 'failed' }
  if (checks.some((c) => c.status === 'error')) return { kind: 'bad', text: 'check failed' }
  if (own?.status === 'skipped') return { kind: 'warn', text: 'skipped' }
  if (own?.status === 'warn' || checks.some((c) => c.status === 'warn')) return { kind: 'warn', text: 'warning' }
  if (own) return { kind: 'good', text: 'built' }
  return { kind: '', text: 'not in last build' }
}

// Everything upstream and downstream of a table, and the table itself.
function connected(tables, name) {
  const byName = new Map(tables.map((t) => [t.name, t]))
  const walk = (next) => {
    const seen = new Set([name])
    for (const at of seen) next(at).forEach((n) => seen.add(n)) // a Set also visits what is added on the way
    return seen
  }
  const up = walk((at) => byName.get(at)?.uses ?? [])
  const down = walk((at) => tables.filter((t) => t.uses.includes(at)).map((t) => t.name))
  return new Set([...up, ...down])
}

// Columns by distance from the start; within a column, near the tables that feed it.
function arrange(tables) {
  const byName = new Map(tables.map((t) => [t.name, t]))
  const depths = new Map()
  const depth = (name, path) => {
    if (depths.has(name)) return depths.get(name)
    if (path.has(name)) return 0 // a loop, which dbt will report
    path.add(name)
    const found = Math.max(0, ...(byName.get(name)?.uses ?? []).map((u) => depth(u, path) + 1))
    path.delete(name)
    depths.set(name, found)
    return found
  }
  const levels = []
  for (const t of tables) (levels[depth(t.name, new Set())] ??= []).push({ key: t.name, uses: [], height: HEIGHT })
  const items = new Map(levels.flat().map((item) => [item.key, item]))

  // A line that skips columns gets a small gap in each one, so it passes between boxes and not behind them.
  const lines = []
  for (const t of tables) {
    for (const from of t.uses) {
      if (!byName.has(from)) continue
      const stops = [from]
      for (let column = depths.get(from) + 1; column < depths.get(t.name); column++) {
        const gap = { key: `${from} ${t.name} ${column}`, uses: [stops.at(-1)], height: 0 }
        levels[column].push(gap)
        stops.push(gap.key)
      }
      items.get(t.name).uses.push(stops.at(-1))
      lines.push({ from, to: t.name, stops: [...stops, t.name] })
    }
  }

  const places = new Map()
  levels.forEach((level, column) => {
    const middle = (item) => {
      const found = item.uses.map((u) => places.get(u)).filter(Boolean).map((p) => p.y + p.height / 2)
      return found.length ? found.reduce((a, b) => a + b, 0) / found.length : Infinity
    }
    const pulls = new Map(level.map((item) => [item, middle(item)]))
    const order = (a, b) => (pulls.get(a) === pulls.get(b) ? a.key.localeCompare(b.key) : pulls.get(a) - pulls.get(b))
    let free = 2
    for (const item of [...level].sort(order)) {
      const wanted = pulls.get(item) - item.height / 2
      const y = Number.isFinite(wanted) ? Math.max(free, wanted) : free
      places.set(item.key, { x: 2 + column * (WIDTH + GAP_X), y, height: item.height })
      free = y + item.height + GAP_Y
    }
  })

  const all = [...places.values()]
  return {
    places,
    lines: lines.map(({ from, to, stops }) => ({
      from, to,
      points: stops.flatMap((stop, i) => {
        const { x, y, height } = places.get(stop)
        const left = [x, y + height / 2]
        const right = [x + WIDTH, y + height / 2]
        return i === 0 ? [right] : i === stops.length - 1 ? [left] : [left, right]
      }),
    })),
    width: Math.max(0, ...all.map((p) => p.x)) + WIDTH + 2,
    height: Math.max(0, ...all.map((p) => p.y + p.height)) + 2,
  }
}

// Curves between columns, and straight across a column that the line passes through.
function curve(points) {
  return points.slice(1).reduce((path, [x, y], i) => {
    const [x0, y0] = points[i]
    const bend = Math.max(GAP_X / 2, (x - x0) / 2)
    return `${path} C${x0 + bend},${y0} ${x - bend},${y} ${x},${y}`
  }, `M${points[0]}`)
}
