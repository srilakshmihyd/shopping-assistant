import { useEffect, useRef, useState } from 'react'
import { api } from '../api.js'

// `reason` says why we ask. onDone runs after a successful sign-in.
export default function SignIn({ reason, onDone }) {
  const [isNew, setIsNew] = useState(true)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function signIn(path, data) {
    setBusy(true)
    setError('')
    try {
      await api('POST', path, data)
      await onDone()
    } catch (problem) {
      setError(problem.message)
      setBusy(false)
    }
  }

  function submit(e) {
    e.preventDefault()
    signIn(isNew ? '/signup' : '/login', Object.fromEntries(new FormData(e.target)))
  }

  return (
    <div className="sign-in">
      <h1>{isNew ? 'Create your account' : 'Sign in'}</h1>
      <p>{reason}</p>
      <form onSubmit={submit}>
        <label>Email<input name="email" type="email" autoComplete="email" required /></label>
        <label>
          Password
          <input name="password" type="password" minLength={isNew ? 8 : undefined} autoComplete={isNew ? 'new-password' : 'current-password'} required />
          {isNew && <span className="muted">At least 8 characters</span>}
        </label>
        {error && <p className="problem" role="alert">{error}</p>}
        <button className="primary" disabled={busy}>{isNew ? 'Create account' : 'Sign in'}</button>
        <button type="button" onClick={() => { setIsNew(!isNew); setError('') }}>
          {isNew ? 'I already have an account' : 'Create a new account'}
        </button>
      </form>
    </div>
  )
}

// The same window, on top of the page the user is on.
export function SignInDialog({ onClose, ...props }) {
  const dialog = useRef(null)

  useEffect(() => {
    if (!dialog.current.open) dialog.current.showModal()
  }, [])

  return (
    <dialog ref={dialog} onClose={onClose} aria-label="Account">
      <SignIn {...props} />
      <button className="close" onClick={() => dialog.current.close()} aria-label="Close">×</button>
    </dialog>
  )
}
