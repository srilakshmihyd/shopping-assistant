import { timeAgo } from '../helpers.js'

const STEPS = [
  ['placed', 'Order placed'],
  ['shipped', 'Shipped'],
  ['out_for_delivery', 'Out for delivery'],
  ['delivered', 'Delivered'],
]

// How far along the parcel is. A delayed or lost parcel stops after "Shipped".
const POSITION = { placed: 0, shipped: 1, delayed: 1, lost: 1, out_for_delivery: 2, delivered: 3 }

export default function Tracking({ purchase }) {
  const { deliveryStatus, trackingNumber, events } = purchase
  const position = POSITION[deliveryStatus] ?? -1

  return (
    <>
      <ol className="steps">
        {STEPS.map(([status, label], i) => (
          <li key={status} className={i <= position ? 'done' : ''} aria-current={i === position ? 'step' : undefined}>{label}</li>
        ))}
      </ol>
      {deliveryStatus === 'delayed' && <p className="problem">Delayed: {events[0].message}</p>}
      {!deliveryStatus && <p className="muted">Sending your order to the store…</p>}
      {trackingNumber && (
        <details>
          <summary>Tracking number {trackingNumber}</summary>
          <ul className="events">
            {events.map((e) => (
              <li key={e.number}>
                {e.message}
                <span className="muted">{e.place}, {timeAgo(e.time)}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  )
}
