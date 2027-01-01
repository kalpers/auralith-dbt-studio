import { useCallback, useEffect, useRef, useState } from 'react'
import { drawChart } from './api.js'

const HOW = { sum: 'Total', average: 'Average', count: 'Number of rows' }
const PERIODS = ['day', 'month', 'quarter', 'year']

// The last choice for each table, kept in this browser only.
const remembered = (id) => { try { return JSON.parse(localStorage.getItem(`chart ${id}`)) ?? {} } catch { return {} } }
const remember = (id, choice) => { try { localStorage.setItem(`chart ${id}`, JSON.stringify(choice)) } catch { /* private window */ } }

const full = (n) => n.toLocaleString(undefined, { maximumFractionDigits: 15 })
const plural = (n, one) => `${n.toLocaleString()} ${one}${n === 1 ? '' : 's'}`

function when(day, period) {
  const date = new Date(`${day}T00:00Z`)
  const say = (options) => date.toLocaleDateString(undefined, { timeZone: 'UTC', ...options })
  if (period === 'year') return say({ year: 'numeric' })
  if (period === 'quarter') return `Q${Math.floor(date.getUTCMonth() / 3) + 1} ${say({ year: 'numeric' })}`
  return say({ year: 'numeric', month: 'short', ...(period === 'day' ? { day: 'numeric' } : {}) })
}

export default function Chart({ id }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(true)
  const last = useRef(0)

  const draw = useCallback(async (choice, keep) => {
    const turn = ++last.current
    setBusy(true)
    setError('')
    try {
      const found = await drawChart(id, choice)
      if (turn !== last.current) return // another choice was made meanwhile
      setData(found)
      if (keep) remember(id, found.choice)
    } catch (e) {
      if (turn === last.current) setError(e.message)
    }
    if (turn === last.current) setBusy(false)
  }, [id])
  useEffect(() => { draw(remembered(id)) }, [draw, id])

  if (!data) return error ? <p className="notice bad" role="alert">{error}</p> : <p className="muted">Drawing the chart…</p>

  const { choice, columns, points, rows, groups, repeated, undated, type } = data
  const numbers = columns.filter((c) => c.kind === 'number')
  const change = (values) => draw({ ...choice, ...values }, true)
  const pick = (key, label, options) => (
    <select aria-label={label} value={choice[key]} onChange={(e) => change({ [key]: e.target.value })}>
      {options.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
    </select>
  )
  const shown = points.filter((p) => p.value !== null)
  const what = choice.how === 'count' ? HOW.count : repeated ? `${HOW[choice.how]} of ${choice.value}` : choice.value
  const caption = `${what} by ${choice.by}${type === 'line' ? `, each ${choice.period}` : ''}`

  return (
    <div>
      <div className="row chart-choices">
        <span>Show</span>
        {numbers.length > 0 && (repeated || choice.how === 'count') && pick('how', 'How to work it out', Object.entries(HOW))}
        {choice.how !== 'count' && <>{repeated && <span>of</span>}{pick('value', 'Number to show', numbers.map((c) => [c.name, c.name]))}</>}
        {numbers.length === 0 && <span>{HOW.count.toLowerCase()}</span>}
        <span>by</span>
        {pick('by', 'Show it by', columns.map((c) => [c.name, c.name]))}
        {type === 'line' && <><span>each</span>{pick('period', 'Period', PERIODS.map((p) => [p, p]))}</>}
      </div>
      {error && <p className="notice bad" role="alert">{error}</p>}
      <figure className={`chart${busy ? ' old' : ''}`} style={{ marginInline: 0 }}>
        {!shown.length ? <p>There’s nothing to draw: {rows ? 'every value is blank.' : 'the table has no rows.'}</p>
          : type === 'line' ? <Line points={points} period={choice.period} caption={caption} /> : <Bars points={points} caption={caption} />}
        <figcaption className="muted">
          {caption}, from {rows === 1 ? 'the only row' : `all ${plural(rows, 'row')}`}.
          {type === 'bars' && groups > points.length && ` The ${points.length} largest are shown, and ${(groups - points.length).toLocaleString()} more aren’t.`}
          {undated > 0 && ` ${plural(undated, 'row')} without a date ${undated === 1 ? 'isn’t' : 'aren’t'} on the line.`}
          {type === 'line' && shown.length < points.length && ' Gaps are periods without a value.'}
        </figcaption>
      </figure>
    </div>
  )
}

function Bars({ points, caption }) {
  const [at, setAt] = useState(null)
  const values = points.map((p) => p.value ?? 0)
  const low = Math.min(0, ...values)
  const range = Math.max(0, ...values) - low || 1
  // The same number of decimals on each, so that they can be compared.
  const top = Math.max(...values.map(Math.abs))
  const digits = values.every(Number.isInteger) ? 0 : top < 1 ? 4 : 2
  const short = (n) => n.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits })
  // Room for the figure at the end of the longest bar.
  const room = Math.max(...points.map((p) => (p.value === null ? 'no value' : short(p.value)).length)) + 1
  const place = (v) => `calc((100% - ${room}ch) * ${(v - low) / range})`
  return (
    <div className="bars" role="list" aria-label={caption}>
      {points.map((p, i) => {
        const name = p.label === null ? 'blank' : p.label || 'empty text'
        const v = p.value ?? 0
        return (
          <div key={i} role="listitem" tabIndex="0" aria-label={`${name}: ${p.value === null ? 'no value' : full(p.value)}, from ${plural(p.rows, 'row')}`}
            onMouseEnter={() => setAt(i)} onMouseLeave={() => setAt(null)} onFocus={() => setAt(i)} onBlur={() => setAt(null)}>
            <span className="name">{p.label ? name : <em>{name}</em>}</span>
            <span className="track">
              <i style={{ left: place(Math.min(0, v)), width: `calc((100% - ${room}ch) * ${Math.abs(v) / range})`, borderRadius: v < 0 ? '4px 0 0 4px' : '0 4px 4px 0' }} />
              <b style={{ left: `calc(${place(Math.max(0, v))} + 6px)` }}>{p.value === null ? <em>no value</em> : short(p.value)}</b>
              {at === i && (
                <span className="tip" style={{ right: 0, top: i > 1 ? 'auto' : 24, bottom: i > 1 ? 24 : 'auto' }}>
                  <strong>{p.value === null ? 'No value' : full(p.value)}</strong>{name}, from {plural(p.rows, 'row')}
                </span>
              )}
            </span>
          </div>
        )
      })}
    </div>
  )
}

const HEIGHT = 280
const TOP = 12
const BOTTOM = 28

// Round steps, such as 0, 5,000 and 10,000, that always include zero.
function ticks(low, high) {
  const rough = (high - low || 1) / 4
  const power = 10 ** Math.floor(Math.log10(rough))
  const step = [1, 2, 5, 10].map((n) => n * power).find((n) => n >= rough * 0.999)
  const from = Math.floor(low / step)
  const to = Math.max(Math.ceil(high / step), from + 1)
  return Array.from({ length: to - from + 1 }, (_, i) => Number(((from + i) * step).toPrecision(12)))
}

function Line({ points, period, caption }) {
  const box = useRef(null)
  const [width, setWidth] = useState(0)
  const [at, setAt] = useState(null)
  useEffect(() => {
    const watch = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width))
    watch.observe(box.current)
    return () => watch.disconnect()
  }, [])
  useEffect(() => setAt(null), [points])

  const values = points.filter((p) => p.value !== null).map((p) => p.value)
  const marks = ticks(Math.min(0, ...values), Math.max(0, ...values))
  const big = Math.max(...marks.map(Math.abs)) >= 10000
  const say = (n) => n.toLocaleString(undefined, big ? { notation: 'compact' } : { maximumFractionDigits: 10 })
  const left = Math.max(...marks.map((m) => say(m).length)) * 7.5 + 10
  const space = Math.max(0, width - left - 12)
  const x = (i) => left + (points.length === 1 ? space / 2 : (i / (points.length - 1)) * space)
  const y = (v) => TOP + (1 - (v - marks[0]) / (marks.at(-1) - marks[0])) * (HEIGHT - TOP - BOTTOM)

  // A break wherever there's no value, and a dot for a value with none on either side.
  const parts = []
  points.forEach((p, i) => {
    if (p.value === null) return
    if (i && points[i - 1].value !== null) parts.at(-1).push(i)
    else parts.push([i])
  })
  const every = Math.max(1, Math.ceil(points.length / Math.max(1, Math.floor(space / (period === 'day' ? 100 : 76)))))

  const nearest = (e) => {
    const from = box.current.getBoundingClientRect().left
    const i = Math.round(((e.clientX - from - left) / (space || 1)) * (points.length - 1))
    setAt(Math.min(points.length - 1, Math.max(0, i || 0)))
  }
  const keys = (e) => {
    const step = { ArrowLeft: -1, ArrowRight: 1 }[e.key]
    if (!step) return
    e.preventDefault()
    setAt((now) => (now === null ? (step > 0 ? 0 : points.length - 1) : Math.min(points.length - 1, Math.max(0, now + step))))
  }
  const point = at === null ? null : points[at]

  return (
    <div className="plot" ref={box} tabIndex="0" role="group" aria-label={`${caption}. Use the left and right arrow keys to read each value.`}
      onPointerMove={nearest} onPointerDown={nearest} onPointerLeave={() => setAt(null)} onKeyDown={keys} onBlur={() => setAt(null)}>
      {width > 0 && (
        <svg height={HEIGHT} aria-hidden="true">
          {marks.map((m) => (
            <g key={m}>
              <line className="grid" x1={left} x2={left + space} y1={y(m)} y2={y(m)} />
              <text x={left - 8} y={y(m) + 4} textAnchor="end">{say(m)}</text>
            </g>
          ))}
          {points.map((p, i) => i % every === 0 && (
            <text key={p.label} x={x(i)} y={HEIGHT - 8} textAnchor={points.length === 1 ? 'middle' : i === 0 ? 'start' : x(i) > left + space - 30 ? 'end' : 'middle'}>{when(p.label, period)}</text>
          ))}
          {parts.map((part) => (part.length > 1
            ? <polyline key={part[0]} className="trend" points={part.map((i) => `${x(i)},${y(points[i].value)}`).join(' ')} />
            : <circle key={part[0]} cx={x(part[0])} cy={y(points[part[0]].value)} r={points.length > 60 ? 2.5 : 5} strokeWidth={points.length > 60 ? 0 : 2} />))}
          {point && <line className="cross" x1={x(at)} x2={x(at)} y1={TOP} y2={HEIGHT - BOTTOM} />}
          {point && point.value !== null && <circle cx={x(at)} cy={y(point.value)} r="6" strokeWidth="2" />}
        </svg>
      )}
      <div role="status">
        {point && (
          <div className="tip" style={{ top: 0, ...(x(at) > width / 2 ? { right: width - x(at) + 10 } : { left: x(at) + 10 }) }}>
            <strong>{point.value === null ? 'No value' : full(point.value)}</strong>{when(point.label, period)}, from {plural(point.rows, 'row')}
          </div>
        )}
      </div>
    </div>
  )
}
