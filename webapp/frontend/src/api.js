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

export const startBuild = (fullRefresh) => post('/build', { full_refresh: fullRefresh })

export const swapSeed = (name) => api(`/seeds/${encodeURIComponent(name)}/swap`, { method: 'POST' })

export const deleteSeed = (name, dropTable) => post(`/seeds/${encodeURIComponent(name)}/delete`, { drop_table: dropTable })

export const restoreSeed = (name) => api(`/seeds/${encodeURIComponent(name)}/restore`, { method: 'POST' })

const post = (path, body, method = 'POST') =>
  api(path, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })

export const keepAsText = (name, columns) => post(`/seeds/${encodeURIComponent(name)}/text`, { columns })

export const previewModel = (model) => post('/models/preview', model)

export const createModel = (model) => post('/models', model)

export const updateModel = (model) => post(`/models/${encodeURIComponent(model.name)}`, model, 'PUT')

export const deleteModel = (name, dropTable) =>
  post(`/models/${encodeURIComponent(name)}/delete`, { drop_table: dropTable })

export const swapModel = (name) => post(`/models/${encodeURIComponent(name)}/swap`)

export function uploadSeed(file, overwrite, sheet) {
  const form = new FormData()
  form.append('file', file)
  form.append('overwrite', overwrite)
  if (sheet != null) form.append('sheet', sheet)
  return api('/seeds', { method: 'POST', body: form })
}
