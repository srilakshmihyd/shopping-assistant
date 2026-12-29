import { useState } from 'react'
import { api } from '../api.js'
import { day, money } from '../helpers.js'
import ProductImage from '../components/ProductImage.jsx'
import Tracking from '../components/Tracking.jsx'
import { useCards } from '../components/useCards.js'

const title = (p) => p.items[0].name + (p.items.length > 1 ? ` and ${p.items.length - 1} more` : '')

const PAYMENT = { paid: 'Paid (test)', refunded: 'Refunded (test)', store: 'Bought at store', rejected: 'Rejected, not charged' }

const DELIVERY = {
  placed: 'Order placed',
  shipped: 'Shipped',
  delayed: 'Delayed',
  out_for_delivery: 'Out for delivery',
  delivered: 'Delivered',
  lost: 'Package lost',
  sold_out: 'Sold out',
}

const SCENARIOS = {
  normal: 'Everything goes well',
  delayed: 'The parcel is delayed',
  lost: 'The parcel gets lost',
  sold_out: 'Sold out after paying',
}

function deliveryText(p) {
  if (p.status === 'store') return 'Track at the store'
  if (p.status === 'rejected') return 'None'
  return DELIVERY[p.deliveryStatus] ?? 'Ordering'
}

export default function Purchases({ purchases, spent, settings, act }) {
  const { cards, error, addCard } = useCards('purchases')
  const waiting = purchases.filter((p) => p.status === 'waiting' || p.status === 'paying')
  const coming = purchases.filter((p) => p.status === 'paid' && p.deliveryStatus !== 'delivered')
  const previous = purchases.filter((p) => PAYMENT[p.status])

  return (
    <div className="page">
      <h1>Purchases</h1>
      <p className="spent">{money(spent)} spent of your {money(settings.monthlyBudget)} budget this month</p>

      <h2 className="section">Waiting for your approval</h2>
      {waiting.length === 0 && <p className="empty">Nothing is waiting for approval.</p>}
      <ul className="approvals">
        {waiting.map((p) => (
          <Approval key={p.id} purchase={p} {...{ spent, settings, cards, error, addCard, act }} />
        ))}
      </ul>

      {coming.length > 0 && (
        <>
          <h2 className="section">On the way</h2>
          <p className="muted">These orders are at our pretend store, so no real parcel is coming.</p>
          <ul className="rows">
            {coming.map((p) => (
              <li key={p.id} className="delivery-row">
                <ProductImage product={p.items[0]} />
                <div>
                  <h3>{title(p)}</h3>
                  <Tracking purchase={p} />
                </div>
              </li>
            ))}
          </ul>
        </>
      )}

      <h2 className="section">Previous purchases</h2>
      {previous.length === 0 && <p className="empty">Purchases you approve or reject will appear here.</p>}
      {previous.length > 0 && (
        <div className="scroll">
          <table>
            <thead><tr><th>Product</th><th>Date</th><th>Total</th><th>Payment</th><th>Delivery</th></tr></thead>
            <tbody>
              {previous.map((p) => (
                <tr key={p.id}>
                  <td>
                    {p.items.map((item, i) => (
                      <p key={i}>{item.quantity > 1 && `${item.quantity} × `}{item.name} <span className="muted">{item.store}</span></p>
                    ))}
                  </td>
                  <td>{day(p.date)}</td>
                  <td className="num">{money(p.total)}</td>
                  <td>{PAYMENT[p.status]}{p.refunded > 0 && p.status === 'paid' && <><br />{money(p.refunded)} refunded</>}{p.card && <><br /><span className="muted">{p.card}</span></>}</td>
                  <td>{deliveryText(p)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

function Approval({ purchase, spent, settings, cards, error, addCard, act }) {
  const [cardId, setCardId] = useState('')
  const [scenario, setScenario] = useState('normal')
  const [busy, setBusy] = useState(false)
  const single = purchase.items.length === 1 ? purchase.items[0] : null
  const chosen = cardId || cards?.[0]?.id

  // The backend checks these limits too. This is only to explain them early.
  let blocked = null
  if (purchase.total > settings.maxPerPurchase) blocked = `This is above your ${money(settings.maxPerPurchase)} limit per purchase.`
  else if (spent + purchase.total > settings.monthlyBudget) blocked = `This would go over your ${money(settings.monthlyBudget)} monthly budget.`

  async function run(path, data) {
    setBusy(true)
    await act(() => api('POST', `/purchases/${purchase.id}/${path}`, data))
    setBusy(false)
  }

  function buyAtStore() {
    if (single) window.open(single.link, '_blank', 'noopener')
    run('store')
  }

  return (
    <li>
      <div className={single ? 'picture' : 'picture several'}>
        {purchase.items.slice(0, 4).map((item, i) => <ProductImage key={i} product={item} />)}
      </div>
      <div className="approval">
        <h3>{single ? single.name : `${purchase.items.length} products from your cart`}</h3>
        {single && <p className="muted">{single.store}</p>}
        <dl>
          {purchase.items.map((item, i) => (
            <div key={i}>
              <dt>
                {single ? 'Product price' : <a href={item.link} target="_blank" rel="noreferrer">{item.name}</a>}
                {item.quantity > 1 && ` × ${item.quantity}`}
              </dt>
              <dd>{money(item.price * item.quantity)}</dd>
            </div>
          ))}
          <div><dt>Taxes (estimate)</dt><dd>{money(purchase.tax)}</dd></div>
          <div><dt>Shipping</dt><dd>Not included</dd></div>
          <div className="total"><dt>Estimated total</dt><dd>{money(purchase.total)}</dd></div>
        </dl>
        {blocked && <p className="problem">{blocked} <a href="#settings">Open Settings</a></p>}
        {error && <p className="problem">{error}</p>}
        {cards?.length > 0 && (
          <div className="choices">
            <label className="pay-with">
              Pay with
              <select id={`card-${purchase.id}`} value={chosen} onChange={(e) => setCardId(e.target.value)}>
                {cards.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select>
            </label>
            <label className="pay-with">
              Then simulate
              <select id={`scenario-${purchase.id}`} value={scenario} onChange={(e) => setScenario(e.target.value)}>
                {Object.entries(SCENARIOS).map(([key, text]) => <option key={key} value={key}>{text}</option>)}
              </select>
            </label>
          </div>
        )}
        <div className="actions">
          {cards?.length === 0 ? (
            <button className="primary" onClick={addCard}>Add a card to pay here</button>
          ) : (
            <button className="primary" disabled={!cards || busy || !!blocked} onClick={() => run('pay', { card_id: chosen, scenario })}>
              {busy ? 'Working…' : `Approve and pay ${money(purchase.total)}`}
            </button>
          )}
          <button disabled={busy} onClick={buyAtStore}>{single ? 'Buy at the store instead' : 'I bought these at the stores'}</button>
          <button disabled={busy} onClick={() => run('reject')}>Reject</button>
        </div>
        <p className="muted">Paying here is a test: no real money moves, and the order goes to our pretend store.</p>
      </div>
    </li>
  )
}
