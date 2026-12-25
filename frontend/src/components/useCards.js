import { useEffect, useState } from 'react'
import { api } from '../api.js'

// The user's saved cards. `cards` is null while loading.
export function useCards(returnPage) {
  const [cards, setCards] = useState(null)
  const [error, setError] = useState('')

  const load = () =>
    api('GET', '/cards')
      .then((r) => {
        setCards(r.cards)
        setError('')
      })
      .catch((e) => {
        setCards([])
        setError(e.message)
      })

  useEffect(() => {
    load()
  }, [])

  async function addCard() {
    try {
      const { url } = await api('POST', '/cards', { return_page: returnPage })
      window.location.assign(url) // Stripe's page. It sends the user back here.
    } catch (e) {
      setError(e.message)
    }
  }

  async function removeCard(id) {
    try {
      await api('DELETE', `/cards/${id}`)
      await load()
    } catch (e) {
      setError(e.message)
    }
  }

  return { cards, error, addCard, removeCard }
}
