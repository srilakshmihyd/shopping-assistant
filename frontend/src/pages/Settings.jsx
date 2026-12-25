import { useState } from 'react'
import { timeAgo } from '../helpers.js'
import { useCards } from '../components/useCards.js'

// The names must match SOURCES in backend/stores.py.
const SOURCES = ['Amazon', 'Google Shopping']

export default function Settings({ user, settings, notifications, onChange, onSignOut }) {
  const update = (changes) => onChange({ ...settings, ...changes })
  const notify = (changes) => update({ notify: { ...settings.notify, ...changes } })

  function toggleSource(source) {
    const sources = settings.sources.includes(source)
      ? settings.sources.filter((s) => s !== source)
      : [...settings.sources, source]
    update({ sources })
  }

  return (
    <div className="page settings">
      <h1>Settings</h1>

      <Section title="Account">
        <div className="account">
          <p>{user.email}</p>
          <button onClick={onSignOut}>Sign out</button>
        </div>
      </Section>

      <Section title="Spending limits">
        <Limits settings={settings} onSave={update} />
      </Section>

      <Section title="Shopping preferences">
        <fieldset>
          <legend>Places to search</legend>
          <div className="stores">
            {SOURCES.map((s) => (
              <label key={s}>
                <input type="checkbox" checked={settings.sources.includes(s)} onChange={() => toggleSource(s)} />
                {s}
              </label>
            ))}
          </div>
        </fieldset>
        <Switch label="Hide products that are out of stock" on={settings.hideOutOfStock} onChange={(v) => update({ hideOutOfStock: v })} />
      </Section>

      <Section title="Payment methods">
        <Cards />
      </Section>

      <Section title="Notifications">
        <p className="muted">Shown on this site and emailed to {user.email}.</p>
        <Switch label="A watchlist price drops" on={settings.notify.price} onChange={(v) => notify({ price: v })} />
        <Switch label="A watchlist product is back in stock" on={settings.notify.restock} onChange={(v) => notify({ restock: v })} />
        <Switch label="A payment goes through" on={settings.notify.payment} onChange={(v) => notify({ payment: v })} />
        <Switch label="A delivery moves or arrives" on={settings.notify.delivery} onChange={(v) => notify({ delivery: v })} />
        {notifications.length > 0 && (
          <>
            <h3 className="recent">Recent notifications</h3>
            <ul className="notifications">
              {notifications.map((n) => (
                <li key={n.id}>{n.text} <span className="muted">{timeAgo(n.time)}</span></li>
              ))}
            </ul>
          </>
        )}
      </Section>
    </div>
  )
}

function Section({ title, children }) {
  return (
    <section>
      <h2>{title}</h2>
      <div>{children}</div>
    </section>
  )
}

function Switch({ label, on, onChange }) {
  return (
    <label className="switch">
      <span>{label}</span>
      <input type="checkbox" role="switch" checked={on} onChange={(e) => onChange(e.target.checked)} />
    </label>
  )
}

function Limits({ settings, onSave }) {
  const [saved, setSaved] = useState(false)

  async function submit(e) {
    e.preventDefault()
    const form = new FormData(e.target)
    setSaved(await onSave({ monthlyBudget: Number(form.get('monthly')), maxPerPurchase: Number(form.get('max')) }))
  }

  return (
    <form className="fields" onSubmit={submit} onChange={() => setSaved(false)}>
      <label>
        Monthly budget ($)
        <input id="monthly" name="monthly" type="number" min="0" step="0.01" required defaultValue={settings.monthlyBudget} />
      </label>
      <label>
        Maximum per purchase ($)
        <input id="max" name="max" type="number" min="0" step="0.01" required defaultValue={settings.maxPerPurchase} />
      </label>
      <button className="primary">{saved ? 'Saved' : 'Save limits'}</button>
    </form>
  )
}

function Cards() {
  const { cards, error, addCard, removeCard } = useCards('settings')

  return (
    <>
      <ul className="cards">
        {cards?.map((c) => (
          <li key={c.id}>
            <div>
              <strong>{c.name}</strong>
              <p className="muted">Expires {c.expiry}</p>
            </div>
            <button onClick={() => removeCard(c.id)} aria-label={`Remove ${c.name}`}>Remove</button>
          </li>
        ))}
      </ul>
      {error && <p className="problem" role="alert">{error}</p>}
      <button onClick={addCard}>Add a card</button>
      <p className="muted card-note">You type the card on Stripe's secure page. This site never sees the full number.</p>
    </>
  )
}
