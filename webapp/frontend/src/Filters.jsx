const BLANKS = [['blank', 'is blank'], ['not_blank', 'is not blank']]
const TESTS = {
  text: [['is', 'is'], ['is_not', 'is not'], ['any_of', 'is one of'], ['none_of', 'is none of'], ['contains', 'contains'], ...BLANKS],
  number: [['is', 'is'], ['is_not', 'is not'], ['more', 'is more than'], ['at_least', 'is at least'], ['less', 'is less than'], ['at_most', 'is at most'], ...BLANKS],
  date: [['is', 'is'], ['is_not', 'is not'], ['more', 'is after'], ['at_least', 'is on or after'], ['less', 'is before'], ['at_most', 'is on or before'], ...BLANKS],
  boolean: [['true', 'is true'], ['false', 'is false'], ...BLANKS],
  other: BLANKS,
}
const NO_VALUE = ['blank', 'not_blank', 'true', 'false']
const INPUT = { text: 'text', number: 'number', date: 'date' }

export default function Filters({ filters, columns, otherTable, onChange }) {
  const find = (f) => columns.find((c) => c.table === f.table && c.source === f.column)
  const start = (c) => ({ table: c.table, column: c.source, op: TESTS[c.kind][0][0], value: '' })
  const change = (index, values) => onChange(filters.map((f, i) => (i === index ? { ...f, ...values } : f)))
  const label = (c) => (c.table === 'join' ? `${otherTable}: ${c.source}` : c.source)

  return (
    <div className="field">
      Only include some rows
      {filters.map((f, i) => {
        const column = find(f)
        return (
          <div className="row choices" role="group" aria-label={`Filter ${i + 1}`} key={i}>
            <select aria-label="Column" value={columns.indexOf(column)} onChange={(e) => change(i, start(columns[e.target.value]))}>
              {columns.map((c, n) => <option key={n} value={n}>{label(c)}</option>)}
            </select>
            <select aria-label="Test" value={f.op} onChange={(e) => change(i, { op: e.target.value })}>
              {TESTS[column.kind].map(([op, text]) => <option key={op} value={op}>{text}</option>)}
            </select>
            {['any_of', 'none_of'].includes(f.op) ? (
              <textarea aria-label="Values, one per line" placeholder="One per line" rows="3" value={f.value} onChange={(e) => change(i, { value: e.target.value })} />
            ) : !NO_VALUE.includes(f.op) && (
              <input type={INPUT[column.kind]} step="any" aria-label="Value" value={f.value} onChange={(e) => change(i, { value: e.target.value })} />
            )}
            <button onClick={() => onChange(filters.filter((_, n) => n !== i))} aria-label={`Remove filter ${i + 1}`}>Remove</button>
          </div>
        )
      })}
      <div className="row choices">
        <button onClick={() => onChange([...filters, start(columns[0])])}>Add a filter</button>
        {filters.length > 1 && <span className="muted">Rows must pass every filter.</span>}
      </div>
    </div>
  )
}
