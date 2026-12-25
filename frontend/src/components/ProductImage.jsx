export default function ProductImage({ product }) {
  return <img className="product-image photo" src={product.image} alt="" loading="lazy" referrerPolicy="no-referrer" />
}
