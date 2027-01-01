import { useState } from 'react'
import DescribeLink from './DescribeLink.jsx'
import ConfirmDelete from './ConfirmDelete.jsx'

export default function ModelList({ saved, disabled, viewing, onView, onEdit, onDelete, onSwap }) {
  const [asking, setAsking] = useState(null)

  return (
    <>
      <ul className="seeds">
        {saved.models.map((m) => (
          <li key={m.name}>
            <div className="row" role="group" aria-label={m.name}>
              {m.name} <span>from {m.source}</span>
              {m.problem && <span>{m.problem}, so it can’t be changed here</span>}
              <div className="end row">
                <button disabled={disabled} aria-pressed={viewing === m.id} onClick={() => onView(m)}>View</button>
                {!m.problem && (
                  <>
                    <button disabled={disabled} onClick={() => onEdit(m)}>Edit</button>
                    <DescribeLink id={`model.${m.name}`} name={m.name} />
                    {m.other_version && (
                      <button disabled={disabled} onClick={() => onSwap(m.name)}>{m.other_version === 'undo' ? 'Undo change' : 'Redo change'}</button>
                    )}
                    <button disabled={disabled} onClick={() => setAsking(m.name)}>Delete</button>
                  </>
                )}
              </div>
            </div>
            {asking === m.name && (
              <ConfirmDelete what="model" name={m.name} usedBy={m.used_by} disabled={disabled}
                onDelete={(dropTable) => { setAsking(null); onDelete(m, dropTable) }} onClose={() => setAsking(null)} />
            )}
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
