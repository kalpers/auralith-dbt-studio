import { useState } from 'react'

export default function ConfirmDelete({ what, name, usedBy, disabled, onDelete, onClose }) {
  const [dropTable, setDropTable] = useState(true)
  if (usedBy.length) {
    return (
      <div className="notice warn" role="status">
        {name} can’t be deleted because it’s used by {usedBy.join(', ')}.
        <div className="row"><button onClick={onClose}>OK</button></div>
      </div>
    )
  }
  return (
    <div className="notice warn" role="status">
      Delete {name}? You can undo this afterwards.
      <div className="row">
        <label>
          <input type="checkbox" checked={dropTable} onChange={(e) => setDropTable(e.target.checked)} /> Also remove its table from the database
        </label>
      </div>
      <div className="row">
        <button disabled={disabled} onClick={() => onDelete(dropTable)}>Delete {what}</button>
        <button onClick={onClose}>Keep it</button>
      </div>
    </div>
  )
}
