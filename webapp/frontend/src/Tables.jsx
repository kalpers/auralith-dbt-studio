export const MOST_ADDED = 5 // and the table it starts from

// The tables added to a model, each matched with one above it.
export default function Tables({ links, columns, name, sourceOf, choices, onAdd, onChange, onRemove }) {
  const from = (table) => columns.filter((c) => c.table === table)
  return (
    <div className="field">
      Combine with
      {links.length > 0 && <p className="muted">For each table, choose the column that holds the same thing in both, such as a customer number.</p>}
      {links.map((link, i) => {
        const above = ['main', ...links.slice(0, i).map((l) => l.id)]
        const other = name(link.source)
        const left = link.left && from(link.to).some((c) => c.source === link.left) ? JSON.stringify([link.to, link.left]) : ''
        return (
          <fieldset className="calc" key={link.id}>
            <legend>{other}</legend>
            <div className="fields">
              <label className="field">
                Match
                <select
                  aria-label={`Match ${other} with`} value={left}
                  onChange={(e) => { const [to, column] = e.target.value ? JSON.parse(e.target.value) : ['main', '']; onChange(link, { to, left: column }) }}
                >
                  <option value="">Choose a column</option>
                  {above.map((table) => (
                    <optgroup key={table} label={name(sourceOf(table))}>
                      {from(table).map((c) => <option key={c.source} value={JSON.stringify([table, c.source])}>{i ? `${name(sourceOf(table))}: ${c.source}` : c.source}</option>)}
                    </optgroup>
                  ))}
                </select>
              </label>
              <label className="field">
                with this column of {other}
                <select aria-label={`Column of ${other}`} value={link.right} onChange={(e) => onChange(link, { right: e.target.value })}>
                  <option value="">Choose a column</option>
                  {from(link.id).map((c) => <option key={c.source}>{c.source}</option>)}
                </select>
              </label>
            </div>
            <div className="row">
              <label>
                Rows without a match{' '}
                <select aria-label={`Rows without a match in ${other}`} value={link.keep} onChange={(e) => onChange(link, { keep: e.target.value })}>
                  <option value="all">Keep them, with blanks</option>
                  <option value="matching">Leave them out</option>
                </select>
              </label>
              <button className="end" aria-label={`Remove ${other}`} onClick={() => onRemove(link)}>Remove</button>
            </div>
          </fieldset>
        )
      })}
      {choices ? (
        <div className="choices">
          <select aria-label="Add a table" value="" onChange={(e) => onAdd(e.target.value)}>
            <option value="" disabled>{links.length ? 'Add another table' : 'Add a table'}</option>
            {choices.map((t) => <option key={t.id} value={t.id}>{t.name} ({t.type})</option>)}
          </select>
        </div>
      ) : <p className="muted">That’s the most tables one model can have. Save this one and start another from it to add more.</p>}
    </div>
  )
}
