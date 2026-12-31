import { useEffect, useRef, useState } from 'react'
import { api, askAgent } from '../api.js'

const MAX_FILES = 4
const MAX_BYTES = 10 * 1024 * 1024

// The help button in the corner, and the chat window it opens.
export default function HelpChat({ user, withAccount, news }) {
  const [open, setOpen] = useState(false)
  const [chat, setChat] = useState({ messages: [], waitingFor: null, canUpload: false })
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(null) // what we are waiting for
  const [steps, setSteps] = useState([]) // what the agent did so far for this answer
  const [problem, setProblem] = useState(null)
  const end = useRef(null)
  const input = useRef(null)
  const button = useRef(null)
  const picker = useRef(null)
  const working = useRef(false)
  const showing = open && Boolean(user)

  useEffect(() => {
    if (!showing) setChat({ messages: [], waitingFor: null, canUpload: false }) // after signing out, nothing stays
    else load().catch((error) => setProblem(error.message))
  }, [showing, user?.email])

  // Something changed for this customer, like a decision of a human agent.
  useEffect(() => {
    if (showing && !working.current) load().catch(() => {})
  }, [news])

  // The server tells us when our files are checked or a refund is sent. In case that gets lost, we also look ourselves.
  useEffect(() => {
    if (!showing || !chat.waitingFor) return
    const timer = setInterval(() => !working.current && load().catch(() => {}), 15000)
    return () => clearInterval(timer)
  }, [showing, chat.waitingFor])

  useEffect(() => {
    end.current?.scrollIntoView({ block: 'nearest' })
  }, [chat, busy, steps])

  // While we wait for an answer the field is switched off, so give the cursor back afterwards.
  useEffect(() => {
    if (showing && !busy) input.current?.focus()
  }, [showing, busy])

  const load = async () => setChat(await api('GET', '/chat'))

  async function run(what, work) {
    working.current = true
    setBusy(what)
    setProblem(null)
    try {
      await work()
      await load()
      return true
    } catch (error) {
      setProblem(error.message)
      return false
    } finally {
      working.current = false
      setBusy(null)
      setSteps([])
    }
  }

  function send(event) {
    event.preventDefault()
    say(text.trim())
  }

  async function say(said) {
    if (!said || busy) return
    const before = chat
    setText('')
    setChat({ ...before, messages: [...before.messages, { from: 'user', text: said }] })
    if (!(await run('One moment…', () => askAgent(said, (step) => setSteps((before) => (before.includes(step) ? before : [...before, step])))))) {
      // It was not saved. Put the text back, so nobody has to type it twice.
      setChat(before)
      setText(said)
    }
  }

  function sendFiles(event) {
    const files = [...event.target.files]
    event.target.value = '' // so the same file can be chosen again
    if (!files.length) return
    // The backend checks this too. Here it saves the customer a long upload for nothing.
    if (files.length > MAX_FILES) return setProblem(`Please choose up to ${MAX_FILES} files.`)
    const tooBig = files.find((file) => file.size > MAX_BYTES)
    if (tooBig) return setProblem(`${tooBig.name} is bigger than 10 MB.`)
    const form = new FormData()
    files.forEach((file) => form.append('files', file))
    run('Uploading…', () => api('POST', '/chat/files', form))
  }

  const startAgain = () => run('One moment…', () => api('POST', '/chat/new'))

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
        <button onClick={startAgain} disabled={Boolean(busy) || chat.messages.length < 2}>Start again</button>
        <button className="help-close" onClick={close} aria-label="Close">×</button>
      </header>
      <div className="help-messages" role="log">
        {chat.messages.map((m, i) => <p key={i} className={`help-message ${m.from}`}>{m.text}</p>)}
        {!busy && !chat.waitingFor && chat.messages.at(-1)?.choices?.length > 0 && (
          <div className="help-choices">
            {chat.messages.at(-1).choices.map((c) => <button key={c.text} onClick={() => say(c.text)}>{c.label}</button>)}
          </div>
        )}
        {steps.map((step) => <p key={step} className="muted">{step}</p>)}
        {(busy || chat.waitingFor) && !steps.length && <p className="muted">{busy || chat.waitingFor}</p>}
        {problem && <p className="problem" role="alert">{problem}</p>}
        <div ref={end} />
      </div>
      <form onSubmit={send}>
        {chat.canUpload && (
          <>
            <input ref={picker} type="file" className="hidden" tabIndex={-1} multiple accept="image/jpeg,image/png,application/pdf" onChange={sendFiles} aria-label="Receipts" />
            <button type="button" className="attach" disabled={Boolean(busy)} onClick={() => picker.current.click()} aria-label="Add receipts" title="Up to 4 files, 10 MB each">📎</button>
          </>
        )}
        <input
          ref={input}
          value={text}
          onChange={(e) => setText(e.target.value)}
          disabled={Boolean(busy)}
          maxLength={1000}
          placeholder="Best Buy, Dec 20, $54.00"
          aria-label="Your message"
        />
        <button className="primary" disabled={Boolean(busy) || !text.trim()}>Send</button>
      </form>
    </section>
  )
}
