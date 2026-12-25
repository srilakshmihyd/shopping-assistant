// inStock is true, false, or null when the store search doesn't tell us.
export default function Stock({ inStock }) {
  if (inStock === null) return <span className="muted">Check stock at store</span>
  return <span className={inStock ? 'stock in' : 'stock'}>{inStock ? 'In stock' : 'Out of stock'}</span>
}
