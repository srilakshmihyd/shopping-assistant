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

// A question to the help agent. onStep is called while it works, like "Reading our rules…".
export async function askAgent(text, onStep) {
  const response = await fetch('/api/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
    body: JSON.stringify({ text }),
  }).catch(() => null)
  const failed = 'I could not read your message just now. Please send it again.'
  if (!response?.ok || !response.body) {
    const body = await response?.json().catch(() => null)
    throw new Error(typeof body?.detail === 'string' ? body.detail : failed)
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let waiting = '' // a message can arrive in pieces
  while (true) {
    const { value, done } = await reader.read().catch(() => ({ done: true }))
    if (done) {
      // The line broke, but the agent goes on. The answer is saved in the chat, and the server tells us when it is there.
      onStep('The connection was interrupted. One moment…')
      return new Promise((go) => setTimeout(go, 4000))
    }
    waiting += value
    const messages = waiting.split('\n\n')
    waiting = messages.pop()
    for (const message of messages) {
      if (!message.startsWith('data: ')) continue
      const news = JSON.parse(message.slice(6))
      if (news.step) onStep(news.step)
      if (news.problem) throw new Error(news.problem)
      if (news.answer) return news.answer
    }
  }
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
