// Which branch this folder is on, how it compares with GitHub, and what to do about it.
export default function Folder({ state, checking, disabled, onLatest, onSwitch }) {
  if (!state) return <div className="folder muted" role="status">Checking GitHub…</div>
  const { branch, main, can, behind, newer, waiting = [], problem, checked } = state
  const away = checked && branch !== main
  return (
    <div className="folder" role="group" aria-label="This folder and GitHub">
      <div className="row">
        {branch ? <span>This folder is on <strong>{branch}</strong></span> : <span>This folder isn’t connected to a branch</span>}
        {can === 'switch'
          ? <button className="primary end" disabled={disabled} onClick={onSwitch}>Switch to {main}</button>
          : !away && branch && <button className={`end${can && behind ? ' primary' : ''}`} disabled={disabled} onClick={onLatest}>Get latest</button>}
      </div>
      <div role="status">
        {checking && <p className="muted">Checking GitHub…</p>}
        {!checking && !checked && <p className="muted">GitHub couldn’t be checked. {problem}</p>}
        {!checking && checked && (
          <>
            {can === 'switch' && <p>Everything committed on this branch is already in {main} on GitHub, so you can switch. Changes you haven’t published are kept.</p>}
            {can === 'latest' && <p className={behind ? '' : 'good'}>{standing(behind, newer)}</p>}
            {problem && <p className="warn">{problem}</p>}
            {problem && away && <p className="muted">You can still publish from here, but “Get latest” only works on {main}.</p>}
            {waiting.length > 0 && (
              <p>
                Waiting to be merged: <strong>{waiting.join(', ')}</strong>. Merge the pull request on GitHub, then come back here
                {can === 'latest' && ' and click “Get latest”. Don’t use “git pull”, which stops when it finds files you published'}.
              </p>
            )}
          </>
        )}
      </div>
    </div>
  )
}

function standing(behind, newer) {
  if (newer) return `GitHub has ${newer} newer ${newer === 1 ? 'file' : 'files'}.`
  return behind ? 'Your published work is merged. Click “Get latest” to finish.' : 'You have the latest version.'
}
