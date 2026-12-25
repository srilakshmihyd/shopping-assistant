import { useEffect, useRef, useState } from 'react'
import { searchStores } from '../api.js'
import { understand } from '../assistant.js'
import { money } from '../helpers.js'
import ProductImage from '../components/ProductImage.jsx'
import Stock from '../components/Stock.jsx'

const EXAMPLES = ['Running shoes under $90', 'A laptop backpack for $70', 'Coffee maker, budget $80']

export default function Shopping({ messages, setMessages, request, setRequest, ...shop }) {
  const [draft, setDraft] = useState('')
  const lastMessage = useRef(null)
  const searching = Boolean(messages.at(-1).loading)
  const firstCount = useRef(messages.length)

  // Bring the newest question into view, but not on first load.
  useEffect(() => {
    if (messages.length > firstCount.current) lastMessage.current?.scrollIntoView({ block: 'start' })
  }, [messages])

  async function send(text) {
    if (!text.trim() || searching) return
    const next = understand(text, request)
    const { sources } = shop.settings
    setRequest(next)
    setDraft('')

    const reply = (message) => setMessages((all) => [...all, { from: 'user', text }, { from: 'assistant', ...message }])
    if (!next.query) return reply({ text: 'What would you like to buy?' })
    if (!next.budget) return reply({ text: `What is your budget for ${next.query}?` })
    if (sources.length === 0) return reply({ text: 'Choose at least one place to search in Settings.' })

    reply({ text: `Searching ${sources.join(' and ')} for ${next.query}…`, loading: true })
    let answer
    try {
      const { products, failed } = await searchStores(next, sources)
      answer = { results: { ...next, products, failed } }
    } catch (error) {
      answer = { text: error.message }
    }
    // Replace the "Searching…" message with the answer.
    setMessages((all) => [...all.slice(0, -1), { from: 'assistant', ...answer }])
  }

  return (
    <div className="page shopping">
      <h1>Hi, I'm Sri's shopping assistant!</h1>

      <div className="chat" aria-live="polite">
        {messages.map((m, i) => (
          <div key={i} className={`message ${m.from}`} ref={i === messages.length - 2 ? lastMessage : null}>
            {m.results ? <Results {...m.results} {...shop} /> : <p>{m.text}</p>}
          </div>
        ))}
      </div>

      <div className="composer">
        <div className="examples">
          {EXAMPLES.map((e) => (
            <button key={e} disabled={searching} onClick={() => send(e)}>{e}</button>
          ))}
        </div>
        <form
          onSubmit={(e) => {
            e.preventDefault()
            send(draft)
          }}
        >
          <input
            id="chat-input"
            aria-label="Message the assistant"
            placeholder="Tell me what you want and your budget"
            autoComplete="off"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
          />
          <button className="primary" disabled={searching}>Send</button>
        </form>
      </div>
    </div>
  )
}

function Results({ query, budget, products, failed, cart, watchlist, settings, onBuy, onWatch, onCart }) {
  const [compare, setCompare] = useState(false)

  const found = products
    .filter((p) => p.inStock !== false || !settings.hideOutOfStock)
    .sort((a, b) => a.price - b.price)

  if (found.length === 0) {
    return <p>I found nothing for “{query}”. Try different words.</p>
  }

  const cheapest = found.find((p) => p.inStock !== false && p.price <= budget)

  const actions = (p) => {
    const watching = watchlist.some((w) => w.id === p.id)
    const inCart = cart.some((c) => c.id === p.id)
    const soldOut = p.inStock === false
    return (
      <div className="card-actions">
        <button className={p === cheapest ? 'primary' : ''} disabled={soldOut} onClick={() => onBuy(p)}>Buy Now</button>
        {inCart ? (
          <a className="button" href="#cart">✓ In cart</a>
        ) : (
          <button disabled={soldOut} onClick={() => onCart(p)}>Add to cart</button>
        )}
        <button className="wide" aria-pressed={watching} onClick={() => onWatch(p)}>{watching ? '✓ In watchlist' : 'Add to watchlist'}</button>
      </div>
    )
  }

  return (
    <>
      <div className="results-head">
        <p>
          {cheapest
            ? `I found ${found.length} results for “${query}”. The cheapest is ${money(cheapest.price)} at ${cheapest.store}.`
            : `Nothing for “${query}” fits ${money(budget)}. Here is what I found.`}
          {failed.length > 0 && ` ${failed.join(' and ')} did not answer this time.`}
        </p>
        <button aria-pressed={compare} onClick={() => setCompare(!compare)}>
          {compare ? 'Show products' : 'Compare prices'}
        </button>
      </div>

      {compare ? (
        <div className="scroll">
          <table>
            <thead>
              <tr><th>Product</th><th>Store</th><th>Price</th><th>Availability</th><th><span className="hidden">Action</span></th></tr>
            </thead>
            <tbody>
              {found.map((p) => (
                <tr key={p.id} className={p === cheapest ? 'best' : ''}>
                  <td><ProductLink product={p} />{p === cheapest && <strong className="flag">Cheapest result</strong>}</td>
                  <td>{p.store}</td>
                  <td className="num">{money(p.price)}</td>
                  <td><Stock inStock={p.inStock} /></td>
                  <td>{actions(p)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <ul className="products">
          {found.map((p) => (
            <li key={p.id}>
              <div className={p === cheapest ? 'picture best' : 'picture'}>
                {p === cheapest && <strong className="flag">Cheapest result</strong>}
                <ProductImage product={p} />
              </div>
              <p className="price">{money(p.price)}</p>
              <h2><ProductLink product={p} /></h2>
              <p className="muted">{p.store}</p>
              {p.delivery && <p className="muted delivery">{p.delivery}</p>}
              <p className="availability">
                <Stock inStock={p.inStock} />
                {p.price > budget && <span className="over">{money(p.price - budget)} over budget</span>}
              </p>
              {actions(p)}
            </li>
          ))}
        </ul>
      )}
    </>
  )
}

function ProductLink({ product }) {
  return <a className="product-link" href={product.link} target="_blank" rel="noreferrer">{product.name}</a>
}
