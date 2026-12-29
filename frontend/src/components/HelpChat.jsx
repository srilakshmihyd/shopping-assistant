import { useEffect, useRef, useState } from 'react'
import { api } from '../api.js'

// The help button in the corner, and the chat window it opens.
export default function HelpChat({ user, withAccount }) {
  const [open, setOpen] = useState(false)
  const [messages, setMessages] = useState([])
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState(null)
  const end = useRef(null)
  const input = useRef(null)
  const button = useRef(null)
  const showing = open && Boolean(user)

  useEffect(() => {
    if (showing) load()
    else setMessages([]) // after signing out, nothing stays on the screen
  }, [showing, user?.email])

  useEffect(() => {
    end.current?.scrollIntoView({ block: 'nearest' })
  }, [messages, busy])

  // While we wait for an answer the field is switched off, so give the cursor back afterwards.
  useEffect(() => {
    if (showing && !busy) input.current?.focus()
  }, [showing, busy])

  async function run(work) {
    setBusy(true)
    setProblem(null)
    try {
      await work()
      return true
    } catch (error) {
      setProblem(error.message)
      return false
    } finally {
      setBusy(false)
    }
  }

  const load = () => run(async () => setMessages((await api('GET', '/chat')).messages))

  async function send(event) {
    event.preventDefault()
    const said = text.trim()
    if (!said || busy) return
    const before = messages
    setText('')
    setMessages([...before, { from: 'user', text: said }])
    const worked = await run(async () => {
      const answer = await api('POST', '/chat', { text: said })
      setMessages([...before, { from: 'user', text: said }, ...answer.messages])
    })
    if (!worked) {
      // It was not saved. Put the text back, so nobody has to type it twice.
      setMessages(before)
      setText(said)
    }
  }

  const startAgain = () => run(async () => {
    await api('POST', '/chat/new')
    setMessages((await api('GET', '/chat')).messages)
  })

  function close() {
    setOpen(false)
    setTimeout(() => button.current?.focus())
  }

  if (!showing) {
    return (
      <button
        ref={button}
        className="help-button primary"
        onClick={() => withAccount('Sign in, so we can find your payment.', () => setOpen(true))}
      >
        Payment problem?
      </button>
    )
  }

  return (
    <section className="help" role="dialog" aria-label="Help with a payment" onKeyDown={(e) => e.key === 'Escape' && close()}>
      <header>
        <h2>Help with a payment</h2>
        <button onClick={startAgain} disabled={busy || messages.length < 2}>Start again</button>
        <button className="help-close" onClick={close} aria-label="Close">×</button>
      </header>
      <div className="help-messages" role="log">
        {messages.map((m, i) => <p key={i} className={`help-message ${m.from}`}>{m.text}</p>)}
        {busy && <p className="muted">One moment…</p>}
        {problem && <p className="problem" role="alert">{problem}</p>}
        <div ref={end} />
      </div>
      <form onSubmit={send}>
        <input
          ref={input}
          value={text}
          onChange={(e) => setText(e.target.value)}
          disabled={busy}
          maxLength={1000}
          placeholder="Best Buy, Dec 20, $54.00"
          aria-label="Your message"
        />
        <button className="primary" disabled={busy || !text.trim()}>Send</button>
      </form>
    </section>
  )
}
