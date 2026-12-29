import { useEffect, useRef, useState } from 'react'
import { api, listenForNews } from './api.js'
import Shopping from './pages/Shopping.jsx'
import Watchlist from './pages/Watchlist.jsx'
import Purchases from './pages/Purchases.jsx'
import Settings from './pages/Settings.jsx'
import Cart from './pages/Cart.jsx'
import Cases from './pages/Cases.jsx'
import SignIn, { SignInDialog } from './pages/SignIn.jsx'
import HelpChat from './components/HelpChat.jsx'

const PAGES = ['Shopping', 'Watchlist', 'Cart', 'Purchases', 'Settings']
const AGENT_PAGE = 'Cases' // only human agents see it

const ICONS = {
  Shopping: 'M5 8h14l-1 12H6zM9 8V7a3 3 0 0 1 6 0v1',
  Watchlist: 'M6 17v-6a6 6 0 0 1 12 0v6l1.5 1.5h-15zM10 21h4',
  Cart: 'M3 4h2.5l2.2 11h10.6L20 7.5H6.3M9.5 19.5h.01M16.5 19.5h.01',
  Purchases: 'M6 3h12v18l-3-2-3 2-3-2-3 2zM9 8h6M9 12h6',
  Cases: 'M4 8h16v11H4zM9 8V5h6v3M4 13h16',
  Settings: 'M4 7h9M17 7h3M4 17h3M11 17h9M15 4.5v5M9 14.5v5',
}

const pageFromUrl = () => {
  const name = window.location.hash.slice(1)
  return [...PAGES, AGENT_PAGE].find((p) => p.toLowerCase() === name) || 'Shopping'
}

export default function App() {
  const [page, setPage] = useState(pageFromUrl)
  const [data, setData] = useState(null) // everything the backend knows about this user
  const [signInFor, setSignInFor] = useState(null) // { reason, then } while the account window is open
  const [notice, setNotice] = useState(null)
  const [messages, setMessages] = useState([
    { from: 'assistant', text: 'Tell me what you want to buy and your budget. I will search Amazon and Google Shopping.' },
  ])
  const [request, setRequest] = useState({ query: '', budget: null })

  const lastSeen = useRef(null) // newest notification already shown

  // Get the latest data, and pop up any notification we haven't shown yet.
  async function refresh() {
    const fresh = await api('GET', '/state')
    const newest = fresh.notifications[0]
    if (newest && lastSeen.current !== null && newest.id > lastSeen.current) {
      setNotice({ text: newest.text, link: newest.page })
    }
    lastSeen.current = newest?.id ?? 0
    setData(fresh)
  }

  const load = () => refresh().catch((error) => setNotice({ text: error.message }))

  useEffect(() => {
    load()
  }, [])

  // Signed in: keep one connection open, and look again only when the server has news.
  const signedIn = Boolean(data?.user)
  useEffect(() => {
    if (signedIn) return listenForNews(load)
  }, [signedIn])

  useEffect(() => {
    const onChange = () => {
      setPage(pageFromUrl())
      window.scrollTo(0, 0)
    }
    window.addEventListener('hashchange', onChange)
    return () => window.removeEventListener('hashchange', onChange)
  }, [])

  useEffect(() => {
    if (!notice) return
    const timer = setTimeout(() => setNotice(null), 7000)
    return () => clearTimeout(timer)
  }, [notice])

  // Run a change on the backend, then show the result. True if it worked.
  async function act(change) {
    try {
      await change()
      await refresh()
      return true
    } catch (error) {
      setNotice({ text: error.message })
      return false
    }
  }

  // Run something that needs an account. Guests get the account window first,
  // and then it runs by itself, so they never have to click twice.
  function withAccount(reason, then) {
    if (data.user) then()
    else setSignInFor({ reason, then })
  }

  async function finishSignIn() {
    await refresh()
    setSignInFor(null)
    signInFor?.then?.()
  }

  function buy(product) {
    withAccount('You need an account to buy this product.', async () => {
      if (await act(() => api('POST', '/purchases', { product_id: product.id }))) {
        setNotice({ text: `Waiting for your approval: ${product.name}`, link: 'Purchases' })
      }
    })
  }

  function addToCart(product) {
    withAccount('We will add this product to your cart as soon as you are signed in.', async () => {
      if (await act(() => api('POST', `/cart/${product.id}`))) {
        setNotice({ text: `Added to your cart: ${product.name}`, link: 'Cart' })
      }
    })
  }

  function toggleWatch(product) {
    const watching = data.watchlist.some((p) => p.id === product.id)
    withAccount('We will add this product to your watchlist and email you when its price drops.', () =>
      act(() => api(watching ? 'DELETE' : 'POST', `/watchlist/${product.id}`)),
    )
  }

  async function signOut() {
    lastSeen.current = null
    await act(() => api('POST', '/logout'))
  }

  if (!data) return <p className="page">{notice?.text ?? 'Loading…'}</p>

  const { user, settings, cart, watchlist, purchases, notifications, spent } = data
  const badges = {
    Watchlist: watchlist.length,
    Cart: cart.reduce((sum, p) => sum + p.quantity, 0),
    Purchases: purchases.filter((p) => p.status === 'waiting').length,
  }

  return (
    <div className="app">
      <header className="side">
        <p className="brand">Shopping assistant</p>
        <nav aria-label="Main">
          {(user?.isAgent ? [...PAGES, AGENT_PAGE] : PAGES).map((name) => (
            <a key={name} href={`#${name.toLowerCase()}`} aria-current={page === name ? 'page' : undefined}>
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d={ICONS[name]} />
              </svg>
              <span>{name}</span>
              {badges[name] > 0 && <b className="badge">{badges[name]}</b>}
            </a>
          ))}
        </nav>
        {!user && page === 'Shopping' && (
          <button className="account-button" onClick={() => setSignInFor({ reason: 'Save products, get price alerts and check out faster.' })}>
            Sign in
          </button>
        )}
        <p className="sample">Payments are in test mode. No real money moves.</p>
      </header>

      <main>
        {page === 'Shopping' && (
          <Shopping
            {...{ cart, watchlist, settings, messages, setMessages, request, setRequest }}
            onBuy={buy}
            onWatch={toggleWatch}
            onCart={addToCart}
          />
        )}
        {page !== 'Shopping' && !user && (
          <div className="page">
            <SignIn reason={`You need an account to see ${page}.`} onDone={finishSignIn} />
          </div>
        )}
        {page === 'Cart' && user && <Cart items={cart} act={act} />}
        {page === 'Watchlist' && user && <Watchlist products={watchlist} act={act} onBuy={buy} onWatch={toggleWatch} onCart={addToCart} />}
        {page === 'Purchases' && user && <Purchases {...{ purchases, spent, settings, act }} />}
        {page === 'Cases' && user && <Cases news={data} setNotice={setNotice} />}
        {page === 'Settings' && user && (
          <Settings
            {...{ user, settings, notifications }}
            onChange={(changed) => act(() => api('PUT', '/settings', changed))}
            onSignOut={signOut}
          />
        )}
      </main>

      {page !== 'Cases' && <HelpChat {...{ user, withAccount }} news={data} />}

      {signInFor && !user && (
        <SignInDialog
          reason={signInFor.reason}
          onDone={finishSignIn}
          onClose={() => setSignInFor(null)}
        />
      )}

      <div className="notice-area" role="status">
        {notice && (
          <div className="notice">
            <span>{notice.text}</span>
            {notice.link && (
              <a href={`#${notice.link.toLowerCase()}`} onClick={() => setNotice(null)}>
                View
              </a>
            )}
            <button onClick={() => setNotice(null)} aria-label="Dismiss">×</button>
          </div>
        )}
      </div>
    </div>
  )
}
