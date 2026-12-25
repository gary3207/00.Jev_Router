// Desktop half of decision-router: while a turn runs, shows the picked model above that chat's input.
// Runs on the computer with the Desktop app: <its Hermes home>/desktop-plugins/decision-router/plugin.js
import { COMPOSER_AREAS, atom, host, useComposerSession, useValue } from '@hermes/plugin-sdk'
import { jsx } from 'react/jsx-runtime'

const $lines = atom({}) // session id -> text of its latest turn
const setLine = (id, text) => $lines.set({ ...$lines.get(), [id]: typeof text === 'string' ? text : '' })

function ModelLine() {
  const { sessionId, storedSessionId } = useComposerSession()
  const lines = useValue($lines)
  const busy = useValue(host.state.busyBySession)
  const text = lines[sessionId] || lines[storedSessionId]
  if (!busy[sessionId] || !text) return null
  return jsx('div', {
    role: 'status',
    style: { color: 'var(--ui-text-secondary)', fontSize: '0.75rem', overflowWrap: 'anywhere', padding: '0.25rem 0.5rem' },
    children: text
  })
}

export default {
  id: 'decision-router',
  name: 'Decision Router',
  register(ctx) {
    ctx.onEvent('message.start', event => setLine(event.session_id, '')) // the last turn's pick is over
    ctx.onEvent('plugin.decision-router.model', event => setLine(event.session_id, event.payload?.text))
    ctx.register({ id: 'model-line', area: COMPOSER_AREAS.top, render: () => jsx(ModelLine, {}) })
  }
}
