import { useState } from 'react'

export default function ModelList({ saved, disabled, onEdit, onDelete, onSwap }) {
  const [asking, setAsking] = useState(null)
  const [dropTable, setDropTable] = useState(true)

  return (
    <>
      <ul className="seeds">
        {saved.models.map((m) => (
          <li key={m.name}>
            <div className="row" role="group" aria-label={m.name}>
              {m.name} <span>from {m.source}</span>
              {m.problem ? <span>{m.problem}, so it can’t be changed here</span> : (
                <>
                  <button disabled={disabled} onClick={() => onEdit(m)}>Edit</button>
                  {m.other_version && (
                    <button disabled={disabled} onClick={() => onSwap(m.name)}>{m.other_version === 'undo' ? 'Undo change' : 'Redo change'}</button>
                  )}
                  <button disabled={disabled} onClick={() => { setAsking(m.name); setDropTable(true) }}>Delete</button>
                </>
              )}
            </div>
            {asking === m.name && (m.used_by.length ? (
              <div className="notice warn" role="status">
                {m.name} can’t be deleted because it’s used by {m.used_by.join(', ')}.
                <div className="row"><button onClick={() => setAsking(null)}>OK</button></div>
              </div>
            ) : (
              <div className="notice warn" role="status">
                Delete {m.name}? You can undo this afterwards.
                <div className="row">
                  <label>
                    <input type="checkbox" checked={dropTable} onChange={(e) => setDropTable(e.target.checked)} /> Also remove its table from the database
                  </label>
                </div>
                <div className="row">
                  <button disabled={disabled} onClick={() => { setAsking(null); onDelete(m, dropTable) }}>Delete model</button>
                  <button onClick={() => setAsking(null)}>Keep it</button>
                </div>
              </div>
            ))}
          </li>
        ))}
      </ul>
      {saved.deleted.length > 0 && (
        <details className="deleted">
          <summary>Deleted models</summary>
          <ul className="seeds">
            {saved.deleted.map((name) => (
              <li className="row" key={name}>
                {name} <button disabled={disabled} onClick={() => onSwap(name)} aria-label={`Bring back ${name}`}>Bring back</button>
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  )
}
