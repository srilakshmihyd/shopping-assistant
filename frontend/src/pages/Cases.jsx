import { useEffect, useState } from 'react'
import { api } from '../api.js'
import { day, money } from '../helpers.js'

// The desk of the human agent: disputes that a person must decide.
export default function Cases({ news, setNotice }) {
  const [list, setList] = useState(null)
  const [openId, setOpenId] = useState(null)
  const [problem, setProblem] = useState(null)

  const load = () => api('GET', '/cases').then(setList).catch((error) => setProblem(error.message))
  useEffect(() => {
    load()
  }, [news])

  if (problem) return <div className="page"><h1>Cases</h1><p className="empty">{problem}</p></div>
  if (!list) return <p className="page">Loading…</p>
  if (openId) return <Case id={openId} onBack={() => { setOpenId(null); load() }} setNotice={setNotice} />

  return (
    <div className="page">
      <h1>Cases</h1>
      <h2 className="section">Waiting for you</h2>
      {list.waiting.length === 0 && <p className="empty">No case is waiting.</p>}
      <CaseList cases={list.waiting} onOpen={setOpenId} />
      {list.decided.length > 0 && <h2 className="section">Decided lately</h2>}
      <CaseList cases={list.decided} onOpen={setOpenId} />
    </div>
  )
}

function CaseList({ cases, onOpen }) {
  return (
    <ul className="rows">
      {cases.map((c) => (
        <li key={c.id} className="case-row">
          <div>
            <h3>{c.products.join(', ')}</h3>
            <p className="muted">{c.kind}, {day(c.since)}{c.status !== 'waiting' && `, ${c.status}`}{c.mine && ', your own dispute'}</p>
            {c.because && <p className="muted">Why a person: {c.because}</p>}
          </div>
          <p className="price">{money(c.total)}</p>
          <button onClick={() => onOpen(c.id)}>Open</button>
        </li>
      ))}
    </ul>
  )
}

function Case({ id, onBack, setNotice }) {
  const [c, setCase] = useState(null)
  const [refund, setRefund] = useState('')
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState(null)

  useEffect(() => {
    api('GET', `/cases/${id}`)
      .then(setCase)
      .catch((error) => setProblem(error.message))
  }, [id])

  async function decide(approve) {
    setBusy(true)
    setProblem(null)
    try {
      await api('POST', `/cases/${id}/decide`, { approve, refund: approve ? Number(refund) : 0, reason })
      setNotice({ text: approve ? `Approved. ${money(Number(refund))} will be refunded.` : 'Rejected. The customer can read your reason.' })
      onBack()
    } catch (error) {
      setProblem(error.message)
      setBusy(false)
    }
  }

  if (!c) return <div className="page"><button onClick={onBack}>Back</button><p>{problem ?? 'Loading…'}</p></div>
  const { payment } = c

  return (
    <div className="page case">
      <button onClick={onBack}>Back to all cases</button>
      <h1>{payment.items.map((i) => i.name).join(', ')}</h1>
      <p className="spent">{c.kind}{c.problem && `: "${c.problem}"`}</p>
      {c.because && <p className="case-why">A person must decide: {c.because}.{c.senior && ' This is a case for a senior agent.'}</p>}

      <div className="case-columns">
        <section>
          <h2 className="section">Payment</h2>
          <dl>
            {payment.items.map((i, n) => <div key={n}><dt>{i.quantity > 1 && `${i.quantity} × `}{i.name}, {i.store}</dt><dd>{money(i.price * i.quantity)}</dd></div>)}
            <div className="total"><dt>Paid on {day(payment.date)}</dt><dd>{money(payment.total)}</dd></div>
            {payment.left < payment.total && <div><dt>Refunded before</dt><dd>{money(payment.total - payment.left)}</dd></div>}
          </dl>
          <p className="muted">Order {payment.order}. Customer {c.customer.number} has {c.customer.disputes} dispute{c.customer.disputes === 1 ? '' : 's'} in 90 days.</p>
          {payment.delivery.length > 0 && (
            <ul className="events">
              {payment.delivery.map((e, n) => <li key={n}>{e.message}<span className="muted">{day(e.time)}</span></li>)}
            </ul>
          )}

          <h2 className="section">Evidence</h2>
          {c.files.length === 0 && <p className="empty">The customer sent no files.</p>}
          {c.files.map((f, n) => (
            <div key={n} className="case-file">
              <h3>{f.name}</h3>
              {f.rejected && <p className="problem">Not opened: {f.rejected.replaceAll('_', ' ')}</p>}
              {f.suspicious.length > 0 && <p className="problem">Careful, this file gives orders to our assistant: “{f.suspicious.join('” “')}”</p>}
              {f.facts && <p>We read: {f.facts.merchant ?? 'no merchant'}, {f.facts.date ?? 'no date'}, {f.facts.total === null ? 'no total' : money(f.facts.total)}</p>}
              {f.pictures.map((p) => <img key={p} src={`/api/cases/${c.id}/pictures/${p}`} alt={`Page of ${f.name}`} />)}
            </div>
          ))}
        </section>

        <section>
          <h2 className="section">Decision</h2>
          {c.decided && <p className="empty">{c.status}, by {c.decided.by}: {c.decided.reason}{c.decided.refund > 0 && ` (${money(c.decided.refund)})`}</p>}
          {!c.decided && c.mine && <p className="empty">This is your own dispute. Another agent must decide it.</p>}
          {!c.decided && !c.mine && (
            <div className="case-decide">
              <label>
                Reason (the customer reads it)
                <textarea value={reason} onChange={(e) => setReason(e.target.value)} maxLength={300} rows={3} />
              </label>
              <label>
                Refund in dollars (at most {money(payment.left)})
                <input type="number" min="0.01" max={payment.left} step="0.01" value={refund} onChange={(e) => setRefund(e.target.value)} />
              </label>
              {problem && <p className="problem" role="alert">{problem}</p>}
              <div className="actions">
                <button className="primary" disabled={busy || reason.trim().length < 5 || !(Number(refund) > 0)} onClick={() => decide(true)}>
                  Approve and refund{Number(refund) > 0 && ` ${money(Number(refund))}`}
                </button>
                <button disabled={busy || reason.trim().length < 5} onClick={() => decide(false)}>Reject</button>
              </div>
            </div>
          )}
          <h2 className="section">Chat</h2>
          <div className="case-chat">
            {c.messages.map((m, n) => <p key={n} className={`help-message ${m.from}`}>{m.text}</p>)}
          </div>
        </section>
      </div>
    </div>
  )
}
