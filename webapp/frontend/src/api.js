async function call(path, options) {
  let response
  try {
    response = await fetch(`/api${path}`, options)
  } catch {
    throw new Error("Can't reach dbt Studio. Check that it's still running in your terminal.")
  }
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    const detail = typeof body.detail === 'string' ? body.detail : 'Something went wrong. Check the terminal for details.'
    throw Object.assign(new Error(detail), body)
  }
  return response
}

export const api = async (path, options) => (await call(path, options)).json()

export async function downloadTable(id, name, format) {
  const response = await call(`/download/${encodeURIComponent(id)}?format=${format}`)
  const link = document.createElement('a')
  link.href = URL.createObjectURL(await response.blob())
  link.download = `${name}.${format}`
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 60000)
}

export const startBuild = (fullRefresh) => post('/build', { full_refresh: fullRefresh })

export const drawChart = (id, choice) => post(`/chart/${encodeURIComponent(id)}`, choice)

export const swapSeed = (name) => api(`/seeds/${encodeURIComponent(name)}/swap`, { method: 'POST' })

export const deleteSeed = (name, dropTable) => post(`/seeds/${encodeURIComponent(name)}/delete`, { drop_table: dropTable })

export const restoreSeed = (name) => api(`/seeds/${encodeURIComponent(name)}/restore`, { method: 'POST' })

const post = (path, body, method = 'POST') =>
  api(path, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })

export const keepAsText = (name, columns) => post(`/seeds/${encodeURIComponent(name)}/text`, { columns })

export const connectPostgres = (login) => post('/postgres', login)

export const forgetPostgres = () => api('/postgres/forget', { method: 'POST' })

export const addTable = (table, rows) => post('/tables', { in_schema: table.schema, name: table.name, rows })

export const refreshTable = (name, rows) => post(`/tables/${encodeURIComponent(name)}/refresh`, { rows })

export const removeTable = (name) => post(`/tables/${encodeURIComponent(name)}/delete`)

export const setUpPostgresBuild = (target) => post('/postgres-build/setup', target)

export const installCore = () => api('/postgres-build/install', { method: 'POST' })

export const startPostgresBuild = (fullRefresh) => post('/postgres-build', { full_refresh: fullRefresh })

export const saveDescription = (table) => post('/descriptions', table, 'PUT')

export const previewModel = (model) => post('/models/preview', model)

export const getLatest = (change = false) => api(`/latest${change ? '?switch=true' : ''}`, { method: 'POST' })

export const publishChanges = (body) => post('/publish', body)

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
