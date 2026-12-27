// What each pretend customer does. k6 runs many of them at the same time.
// In a visit of 10 minutes: 3 searches, 6 cart clicks, and 1 purchase.
import http from 'k6/http'
import { check, sleep } from 'k6'
import exec from 'k6/execution'

const SITE = __ENV.SITE
// How many customers, and when. "60s:500 180s:500" means: grow to 500 in a minute, then stay for 3.
const STAGES = (__ENV.STAGES || '10s:10 50s:10').split(' ').map((stage) => {
  const [duration, target] = stage.split(':')
  return { duration, target: Number(target) }
})
// Only in a stress test: how many customers each step adds. The report then shows every size.
const STEP = Number(__ENV.STEP || 0)
const sizes = {}
for (const { target } of STEP ? STAGES : []) {
  sizes[`http_req_duration{step:page,size:${target}}`] = ['p(95)<500']
  sizes[`http_req_failed{size:${target}}`] = ['rate<0.01']
}

export const options = {
  stages: [...STAGES, { duration: '10s', target: 0 }],
  // Our goals for each step: 95 of 100 customers must wait less than this (milliseconds).
  thresholds: {
    'http_req_duration{step:page}': ['p(95)<500'],
    'http_req_duration{step:search}': ['p(95)<3000'],
    'http_req_duration{step:cart}': ['p(95)<500'],
    'http_req_duration{step:checkout}': ['p(95)<500'],
    'http_req_duration{step:pay}': ['p(95)<2500'],
    http_req_failed: ['rate<0.01'],
    ...sizes,
  },
  summaryTrendStats: ['med', 'p(95)', 'p(99)', 'max'],
}

// Like in real life: a few searches are very popular, and many are rare.
const POPULAR = ['headphones', 'running shoes', 'coffee maker', 'backpack', 'yoga mat']
const pickSearch = () =>
  Math.random() < 0.7 ? POPULAR[Math.floor(Math.random() * POPULAR.length)] : `rare thing ${Math.floor(Math.random() * 500)}`

const chance = (n) => Math.random() < n
const think = () => sleep(1 + Math.random() * 2) // people read before they click

function send(method, path, step, data) {
  const tags = { step, name: step }
  if (STEP) tags.size = String(Math.ceil(exec.instance.vusActive / STEP) * STEP)
  const answer = http.request(method, `${SITE}/api${path}`, data ? JSON.stringify(data) : null, {
    cookies: { session: `load-${((__VU - 1) % 2000) + 1}` },
    headers: { 'Content-Type': 'application/json' },
    tags,
  })
  check(answer, { [`${step} works`]: (r) => r.status === 200 })
  return answer
}

const page = () => send('GET', '/state', 'page')

function search() {
  const answer = send('GET', `/search?q=${encodeURIComponent(pickSearch())}&budget=100`, 'search')
  const products = answer.status === 200 ? answer.json('products') : []
  return products[Math.floor(Math.random() * products.length)]
}

function addToCart(product) {
  send('POST', `/cart/${encodeURIComponent(product.id)}`, 'cart')
  page() // the website refreshes itself after each change
}

function buy() {
  // If a step failed, the check has counted it, and this customer gives up.
  const product = search()
  if (!product) return
  think()
  addToCart(product)
  think()
  send('POST', '/cart/checkout', 'checkout')
  const waiting = (page().json('purchases') || []).find((p) => p.status === 'waiting')
  const card = (send('GET', '/cards', 'cards').json('cards') || [])[0]
  think()
  if (waiting && card) send('POST', `/purchases/${waiting.id}/pay`, 'pay', { card_id: card.id })
  page()
}

export default function () {
  if (__ITER === 0) {
    sleep(Math.random() * 10) // not everyone at the same second
    page() // the page is opened. From now on it only listens for news: see listeners.py
  }
  const started = Date.now()

  if (chance(1 / 60)) buy()
  else if (chance(2 / 60)) search()
  else if (chance(6 / 60)) addToCart({ id: `load-${Math.floor(Math.random() * 20)}` })

  sleep(Math.max(0, 10 - (Date.now() - started) / 1000))
}
