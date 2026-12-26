// The two calls the Genie UI makes. Both carry the same bearer token as every
// other endpoint -- identity is per-user, never a session cookie.

const BASE = (import.meta.env.VITE_API_BASE || '').replace(/\/+$/, '')

/** Mint a throwaway user + token for the demo (POST /api/eval/token). */
export async function mintToken(profile = {}) {
  const res = await fetch(`${BASE}/api/eval/token`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      diet: 'veg',
      allergens: ['peanut'],
      city: 'Bengaluru',
      budget: 500,
      ...profile,
    }),
  })
  if (!res.ok) throw new Error(`token ${res.status}: ${await res.text()}`)
  const { token } = await res.json()
  return token
}

/**
 * Stream one agent turn.
 *
 * Why not EventSource: it can only do GET, and we need POST + an Authorization
 * header. So we use fetch() and parse the SSE frames ourselves. Frames are
 * separated by a blank line; `event:` names the type, `data:` is the JSON.
 */
export async function streamChat({ message, token, onEvent, signal }) {
  const res = await fetch(`${BASE}/api/agent/chat`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
      Accept: 'text/event-stream',
    },
    body: JSON.stringify({ message }),
    signal,
  })
  if (!res.ok || !res.body) {
    throw new Error(`agent ${res.status}: ${(await res.text()).slice(0, 200)}`)
  }

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''

  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })

    let cut
    while ((cut = buffer.indexOf('\n\n')) !== -1) {
      const frame = buffer.slice(0, cut)
      buffer = buffer.slice(cut + 2)

      let event = 'message'
      let data = ''
      for (const line of frame.split('\n')) {
        if (line.startsWith('event:')) event = line.slice(6).trim()
        else if (line.startsWith('data:')) data += line.slice(5).trim()
      }
      if (!data) continue
      try {
        onEvent(event, JSON.parse(data))
      } catch {
        onEvent(event, { raw: data })
      }
    }
  }
}

/** The user's YES: place the order with the receipt the agent minted. */
export async function placeOrder({ token, confirmationId, confirmHighValue = false }) {
  const res = await fetch(`${BASE}/api/orders`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({
      confirmation_id: confirmationId,
      confirm_high_value: confirmHighValue,
    }),
  })
  const body = await res.json()
  if (!res.ok) {
    const err = new Error(body.error || body.detail || `order ${res.status}`)
    err.code = body.error
    throw err
  }
  return body
}

export async function getOrder({ token, orderId }) {
  const res = await fetch(`${BASE}/api/orders/${orderId}`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  const body = await res.json()
  if (!res.ok) throw new Error(body.detail || `order ${res.status}`)
  return body
}

export async function cancelOrder({ token, orderId }) {
  const res = await fetch(`${BASE}/api/orders/${orderId}/cancel`, {
    method: 'POST',
    headers: { Authorization: `Bearer ${token}` },
  })
  const body = await res.json()
  if (!res.ok) {
    const err = new Error(body.detail || body.error || `cancel ${res.status}`)
    err.code = body.error
    throw err
  }
  return body
}
