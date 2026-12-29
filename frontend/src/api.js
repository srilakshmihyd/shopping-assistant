// Every call to the backend goes through here.

export async function api(method, path, data) {
  const response = await fetch(`/api${path}`, {
    method,
    // Files go as they are; the browser writes their header itself.
    headers: data && !(data instanceof FormData) ? { 'Content-Type': 'application/json' } : {},
    body: data instanceof FormData ? data : data && JSON.stringify(data),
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

// Calls onNews when something changed for this user. Returns a function that stops it.
export function listenForNews(onNews) {
  let source, retry
  let first = true

  function connect() {
    source = new EventSource('/api/events')
    source.onmessage = onNews
    source.onopen = () => {
      if (!first) onNews() // we may have missed something while disconnected
      first = false
    }
    source.onerror = () => {
      // Short breaks are repaired by the browser. If it gave up, we try again.
      if (source.readyState !== EventSource.CLOSED) return
      clearTimeout(retry)
      retry = setTimeout(connect, 5000 + Math.random() * 5000)
    }
  }

  connect()
  const safety = setInterval(onNews, 5 * 60_000) // just in case, every 5 minutes
  return () => {
    clearInterval(safety)
    clearTimeout(retry)
    source.close()
  }
}
