export async function api(path, options) {
  let response
  try {
    response = await fetch(`/api${path}`, options)
  } catch {
    throw new Error("Can't reach dbt Studio. Check that it's still running in your terminal.")
  }
  const body = await response.json().catch(() => ({}))
  if (!response.ok) {
    const detail = typeof body.detail === 'string' ? body.detail : 'Something went wrong. Check the terminal for details.'
    throw Object.assign(new Error(detail), body)
  }
  return body
}

export const startBuild = (fullRefresh) =>
  api('/build', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ full_refresh: fullRefresh }),
  })

export const swapSeed = (name) => api(`/seeds/${encodeURIComponent(name)}/swap`, { method: 'POST' })

export const keepAsText = (name, columns) =>
  api(`/seeds/${encodeURIComponent(name)}/text`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ columns }),
  })

export function uploadSeed(file, overwrite, sheet) {
  const form = new FormData()
  form.append('file', file)
  form.append('overwrite', overwrite)
  if (sheet != null) form.append('sheet', sheet)
  return api('/seeds', { method: 'POST', body: form })
}
