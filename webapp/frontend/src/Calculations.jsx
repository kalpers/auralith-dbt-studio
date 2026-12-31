import { Test, firstTest } from './Filters.jsx'

const KINDS = { maths: 'Maths', label: 'If/then label', text: 'Join text' }
const SIGNS = [['add', '+', 'plus'], ['subtract', '−', 'minus'], ['multiply', '×', 'times'], ['divide', '÷', 'divided by']]
const SEPARATORS = [[' ', 'a space'], [', ', 'a comma'], [' - ', 'a dash'], ['', 'nothing']]
const NUMBER = { table: 'number', column: '', value: '' }

export const resultKind = (calc) => (calc.kind === 'maths' ? 'number' : 'text')
// What it reads: columns of either table, or other calculations.
export const uses = (calc) => (calc.kind === 'label' ? calc.rules : calc.parts).filter((p) => p.table !== 'number' && p.column)

const refer = (c) => (c ? { table: c.table, column: c.source, value: '' } : { table: 'main', column: '', value: '' })

function fresh(kind, id, columns) {
  const calc = { id, name: '', kind, op: 'multiply', parts: [], rules: [], otherwise: '', separator: ' ' }
  if (kind === 'label') return { ...calc, rules: [startRule(columns[0])] }
  return { ...calc, parts: [refer(), refer()] }
}
const startRule = (c) => ({ table: c.table, column: c.source, op: firstTest(c.kind), value: '', result: '' })

// `columns` holds the calculated ones too, in the same order as `calcs`, with `own` as their table.
export default function Calculations({ title = 'Calculated columns', own = 'calc', kinds = Object.keys(KINDS), calcs, columns, label, nextId, onChange, onRemove, children }) {
  const change = (index, values) => onChange(calcs.map((c, i) => (i === index ? { ...c, ...values } : c)))
  const add = (kind) => onChange([...calcs, fresh(kind, nextId(), columns)])

  return (
    <div className="field">
      {title}
      {children}
      {calcs.map((calc, i) => {
        // Only the ones above, so that none can depend on itself.
        const above = new Set(calcs.slice(0, i).map((c) => c.id))
        const usable = columns.filter((c) => c.table !== own || above.has(c.source))
        const set = (values) => change(i, values)
        return (
          <fieldset className="calc" key={calc.id}>
            <legend>{KINDS[calc.kind]}</legend>
            <div className="row choices">
              <label>Name <input type="text" size="16" value={calc.name} onChange={(e) => set({ name: e.target.value })} /></label>
              <span>=</span>
              {calc.kind === 'maths' && <Maths calc={calc} columns={usable.filter((c) => c.kind === 'number')} label={label} prompt={own === 'total' ? 'Choose a total' : undefined} onChange={set} />}
              {calc.kind === 'text' && <Joined calc={calc} columns={usable.filter((c) => c.kind !== 'other')} label={label} onChange={set} />}
              <button className="end" aria-label={`Remove the calculation ${calc.name || i + 1}`} onClick={() => onRemove(calc)}>Remove</button>
            </div>
            {calc.kind === 'label' && <Labels calc={calc} columns={usable} label={label} onChange={set} />}
          </fieldset>
        )
      })}
      <div className="row choices">
        {kinds.map((kind) => <button key={kind} onClick={() => add(kind)}>Add {KINDS[kind].toLowerCase()}{own === 'total' && ' on totals'}</button>)}
      </div>
      {calcs.length > 0 && <p className="muted">Each one can use those above it. Untick a step in the list of columns to leave it out of the result.</p>}
    </div>
  )
}

function Pick({ part, columns, label, name, numbers, prompt = 'Choose a column', onChange }) {
  const at = columns.findIndex((c) => c.table === part.table && c.source === part.column)
  return (
    <>
      <select
        aria-label={name} value={part.table === 'number' ? 'number' : at < 0 ? '' : at}
        onChange={(e) => onChange(e.target.value === 'number' ? NUMBER : refer(columns[e.target.value]))}
      >
        <option value="" disabled>{prompt}</option>
        {numbers && <option value="number">A number</option>}
        {columns.map((c, n) => <option key={n} value={n}>{label(c)}</option>)}
      </select>
      {part.table === 'number' && (
        <input type="number" step="any" aria-label={`${name}: number`} value={part.value} onChange={(e) => onChange({ ...part, value: e.target.value })} />
      )}
    </>
  )
}

function Maths({ calc, columns, label, prompt, onChange }) {
  const part = (i) => (
    <Pick
      part={calc.parts[i]} columns={columns} label={label} name={i ? 'Second part' : 'First part'} numbers prompt={prompt}
      onChange={(p) => onChange({ parts: calc.parts.map((old, n) => (n === i ? p : old)) })}
    />
  )
  return (
    <>
      {part(0)}
      <select className="sign" aria-label="Sign" value={calc.op} onChange={(e) => onChange({ op: e.target.value })}>
        {SIGNS.map(([op, sign, words]) => <option key={op} value={op} aria-label={words}>{sign}</option>)}
      </select>
      {part(1)}
    </>
  )
}

function Joined({ calc, columns, label, onChange }) {
  const { parts, separator } = calc
  // One set by hand in the file is kept as it is.
  const separators = SEPARATORS.some(([s]) => s === separator) ? SEPARATORS : [...SEPARATORS, [separator, separator]]
  return (
    <>
      {parts.map((part, i) => (
        <Pick key={i} part={part} columns={columns} label={label} name={`Text ${i + 1}`} onChange={(p) => onChange({ parts: parts.map((old, n) => (n === i ? p : old)) })} />
      ))}
      <button onClick={() => onChange({ parts: [...parts, refer()] })}>Add another</button>
      {parts.length > 2 && <button onClick={() => onChange({ parts: parts.slice(0, -1) })}>Remove last</button>}
      <label>
        with{' '}
        <select value={separator} onChange={(e) => onChange({ separator: e.target.value })}>
          {separators.map(([s, text]) => <option key={s} value={s}>{text}</option>)}
        </select>{' '}
        between
      </label>
    </>
  )
}

function Labels({ calc, columns, label, onChange }) {
  const { rules } = calc
  const change = (index, values) => onChange({ rules: rules.map((r, i) => (i === index ? { ...r, ...values } : r)) })
  return (
    <>
      {rules.map((rule, i) => {
        const column = columns.find((c) => c.table === rule.table && c.source === rule.column)
        return (
          <div className="row choices" role="group" aria-label={`Rule ${i + 1}`} key={i}>
            <span>{i ? 'or if' : 'If'}</span>
            <select aria-label="Column" value={columns.indexOf(column)} onChange={(e) => change(i, { ...startRule(columns[e.target.value]), result: rule.result })}>
              {columns.map((c, n) => <option key={n} value={n}>{label(c)}</option>)}
            </select>
            <Test kind={column.kind} rule={rule} onChange={(values) => change(i, values)} />
            <label>then <input type="text" size="12" aria-label="Label" value={rule.result} onChange={(e) => change(i, { result: e.target.value })} /></label>
            {rules.length > 1 && <button aria-label={`Remove rule ${i + 1}`} onClick={() => onChange({ rules: rules.filter((_, n) => n !== i) })}>Remove</button>}
          </div>
        )
      })}
      <div className="row choices">
        <label>Otherwise <input type="text" size="12" value={calc.otherwise} onChange={(e) => onChange({ otherwise: e.target.value })} /></label>
        <button onClick={() => onChange({ rules: [...rules, startRule(columns[0])] })}>Add a rule</button>
      </div>
      <p className="muted">The first rule that matches wins. Blanks get no label, unless a rule says “is blank”.</p>
    </>
  )
}
