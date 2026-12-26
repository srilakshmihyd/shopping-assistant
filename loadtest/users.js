// What each pretend user does. k6 runs many of them at the same time.
import http from 'k6/http'
import { check, sleep } from 'k6'

const SITE = __ENV.SITE
const headers = { Host: 'loadtest.internal' } // tells the load balancer: send this to the test pods
const USERS = Number(__ENV.USERS || 10)
const HOLD = __ENV.HOLD || '3m'

export const options = {
  stages: [
    { duration: __ENV.RAMP || '1m', target: USERS }, // they arrive little by little
    { duration: HOLD, target: USERS }, // and stay
    { duration: '10s', target: 0 },
  ],
  // Our goals. A cross in the report means we missed one.
  thresholds: {
    'http_req_duration{kind:click}': ['p(95)<500'],
    'http_req_duration{kind:search}': ['p(95)<3000'],
    http_req_failed: ['rate<0.01'],
  },
  summaryTrendStats: ['med', 'p(95)', 'p(99)', 'max'],
}

// Like in real life: a few searches are very popular, and many are rare.
const POPULAR = ['headphones', 'running shoes', 'coffee maker', 'backpack', 'yoga mat']

function pickSearch() {
  if (Math.random() < 0.7) return POPULAR[Math.floor(Math.random() * POPULAR.length)]
  return `rare thing ${Math.floor(Math.random() * 500)}`
}

const chance = (n) => Math.random() < n

export function setup() {
  const answer = http.get(`${SITE}/api/state`, { headers, cookies: { session: 'load-1' }, tags: { kind: 'click' } })
  if (!answer.json('user')) throw new Error('The pretend users are missing. Run: ./loadtest/run.sh start')
}

export default function () {
  const cookies = { session: `load-${((__VU - 1) % 2000) + 1}` }
  const click = { headers, cookies, tags: { kind: 'click' } }
  if (__ITER === 0) sleep(Math.random() * 10) // not everyone at the same second

  // One round is 10 seconds: the page asks "anything new?" once.
  const started = Date.now()
  check(http.get(`${SITE}/api/state`, click), { 'page update works': (r) => r.status === 200 })

  // 3 searches in 10 minutes = 3 out of 60 rounds
  if (chance(3 / 60)) {
    const address = `${SITE}/api/search?q=${encodeURIComponent(pickSearch())}&budget=100`
    const answer = http.get(address, { headers, cookies, tags: { kind: 'search', name: 'search' } })
    check(answer, { 'search finds products': (r) => r.status === 200 && r.json('products').length > 0 })
  }
  // 10 other clicks in 10 minutes. After a change, the page updates itself again.
  if (chance(10 / 60)) {
    const product = `load-${Math.floor(Math.random() * 20)}`
    const answer = http.post(`${SITE}/api/cart/${product}`, null, { ...click, tags: { kind: 'click', name: 'add to cart' } })
    check(answer, { 'add to cart works': (r) => r.status === 200 })
    http.get(`${SITE}/api/state`, click)
  }
  sleep(Math.max(0, 10 - (Date.now() - started) / 1000))
}
