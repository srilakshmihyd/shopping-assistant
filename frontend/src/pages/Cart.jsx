import { api } from '../api.js'
import { money } from '../helpers.js'
import ProductImage from '../components/ProductImage.jsx'
import Stock from '../components/Stock.jsx'

const QUANTITIES = Array.from({ length: 20 }, (_, i) => i + 1)

export default function Cart({ items, act }) {
  const count = items.reduce((sum, p) => sum + p.quantity, 0)
  const subtotal = items.reduce((sum, p) => sum + p.price * p.quantity, 0)

  const remove = (p) => act(() => api('DELETE', `/cart/${p.id}`))

  const moveToWatchlist = (p) =>
    act(async () => {
      await api('POST', `/watchlist/${p.id}`)
      await api('DELETE', `/cart/${p.id}`)
    })

  async function checkOut() {
    if (await act(() => api('POST', '/cart/checkout'))) window.location.hash = 'purchases'
  }

  return (
    <div className="page">
      <h1>Cart</h1>
      {items.length === 0 && (
        <p className="empty">Your cart is empty. Search in <a href="#shopping">Shopping</a>, then choose Add to cart on a product.</p>
      )}
      <ul className="rows">
        {items.map((p) => (
          <li key={p.id} className="row">
            <ProductImage product={p} />
            <div className="row-text">
              <h2><a className="product-link" href={p.link} target="_blank" rel="noreferrer">{p.name}</a></h2>
              <p className="muted">{p.store}</p>
              <p className="availability"><Stock inStock={p.inStock} /></p>
            </div>
            <div className="row-price">
              <p className="price">{money(p.price * p.quantity)}</p>
              {p.quantity > 1 && <p className="muted">{money(p.price)} each</p>}
            </div>
            <div className="actions">
              <select
                aria-label={`Quantity of ${p.name}`}
                value={p.quantity}
                onChange={(e) => act(() => api('PUT', `/cart/${p.id}`, { quantity: Number(e.target.value) }))}
              >
                {QUANTITIES.map((n) => <option key={n} value={n}>Qty {n}</option>)}
              </select>
              <button onClick={() => moveToWatchlist(p)}>Move to watchlist</button>
              <button onClick={() => remove(p)}>Remove</button>
            </div>
          </li>
        ))}
      </ul>
      {items.length > 0 && (
        <div className="checkout">
          <div>
            <p>Subtotal ({count} {count === 1 ? 'item' : 'items'})</p>
            <p className="price">{money(subtotal)}</p>
            <p className="muted">Tax is added in the next step, where you approve the purchase.</p>
          </div>
          <button className="primary" onClick={checkOut}>Check out</button>
        </div>
      )}
    </div>
  )
}
