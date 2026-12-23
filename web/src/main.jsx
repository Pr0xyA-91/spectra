import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App.jsx'
import ErrorBoundary from './components/ErrorBoundary.jsx'
import './index.css'

// Attach per-session X-Spectra-Token (injected into index.html by spectra-shell / web_server)
// to all same-origin /api/* requests.
(() => {
  if (typeof window === 'undefined' || typeof window.fetch !== 'function') return
  const meta = document.querySelector('meta[name="spectra-api-token"]')
  const token = (meta?.getAttribute('content') || '').trim()
  if (!token) return
  const origFetch = window.fetch.bind(window)
  window.fetch = (input, init) => {
    try {
      const rawUrl = typeof input === 'string' ? input : input instanceof Request ? input.url : String(input || '')
      const parsed = new URL(rawUrl, window.location.origin)
      if (parsed.origin === window.location.origin && parsed.pathname.startsWith('/api/')) {
        const headers = new Headers(
          init?.headers || (input instanceof Request ? input.headers : undefined)
        )
        if (!headers.has('X-Spectra-Token')) {
          headers.set('X-Spectra-Token', token)
        }
        return origFetch(input, { ...(init || {}), headers })
      }
    } catch {
      // Fall through to native fetch on unparseable input
    }
    return origFetch(input, init)
  }
})()

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <ErrorBoundary variant="app">
      <App />
    </ErrorBoundary>
  </React.StrictMode>,
)
