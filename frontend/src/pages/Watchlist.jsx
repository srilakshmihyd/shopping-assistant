import { useState } from 'react'
import { api } from '../api.js'
import { money, timeAgo } from '../helpers.js'
import ProductImage from '../components/ProductImage.jsx'
import Stock from '../components/Stock.jsx'

export default function Watchlist({ products, act, onBuy, onWatch, onCart }) {
  const [checking, setChecking] = useState(null)

  async function check(product) {
    setChecking(product.id)
    await act(() => api('POST', `/watchlist/${product.id}/check`))
    setChecking(null)
  }

  return (
    <div className="page">
      <h1>Watchlist</h1>
      <p className="spent">We check these once a day and email you when a price drops or a product is back in stock.</p>
      {products.length === 0 && (
        <p className="empty">
          Your watchlist is empty. Search in <a href="#shopping">Shopping</a>, then choose Add to watchlist on a product.
        </p>
      )}
      <ul className="rows">
        {products.map((product) => (
          <li key={product.id} className="row">
            <ProductImage product={product} />
            <div className="row-text">
              <h2><a className="product-link" href={product.link} target="_blank" rel="noreferrer">{product.name}</a></h2>
              <p className="muted">{product.store}</p>
              <p className="availability">
                <Stock inStock={product.inStock} />
                <span className="muted">Checked {timeAgo(product.checkedAt)}</span>
              </p>
            </div>
            <p className="price">{money(product.price)}</p>
            <div className="actions">
              <button className="primary" disabled={product.inStock === false} onClick={() => onBuy(product)}>Buy Now</button>
              <button disabled={product.inStock === false} onClick={() => onCart(product)}>Add to cart</button>
              <button disabled={checking === product.id} onClick={() => check(product)}>{checking === product.id ? 'Checking…' : 'Check now'}</button>
              <button onClick={() => onWatch(product)}>Stop tracking</button>
            </div>
          </li>
        ))}
      </ul>
    </div>
  )
}
