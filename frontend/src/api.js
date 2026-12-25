// Every call to the backend goes through here.

export async function api(method, path, data) {
  const response = await fetch(`/api${path}`, {
    method,
    headers: data ? { 'Content-Type': 'application/json' } : {},
    body: data ? JSON.stringify(data) : undefined,
  }).catch(() => null)
  const body = await response?.json().catch(() => null)
  if (!response?.ok || !body) {
    throw new Error(typeof body?.detail === 'string' ? body.detail : 'Something went wrong. Is the backend running?')
  }
  return body
}

export function searchStores({ query, budget }, sources) {
  const params = new URLSearchParams({ q: query, budget: Math.ceil(budget) })
  sources.forEach((s) => params.append('source', s))
  return api('GET', `/search?${params}`) // { products, failed }
}
