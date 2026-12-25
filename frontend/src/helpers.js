export const money = (n) => n.toLocaleString('en-US', { style: 'currency', currency: 'USD' })

export const day = (time) => new Date(time).toLocaleDateString('en-US', { month: 'short', day: 'numeric' })

export function timeAgo(time) {
  const minutes = Math.floor((Date.now() - time) / 60_000)
  if (minutes < 1) return 'just now'
  if (minutes < 60) return `${minutes} min ago`
  if (minutes < 24 * 60) return `${Math.floor(minutes / 60)} hr ago`
  return `on ${day(time)}`
}
