// Run: node --test tests/desktop.test.mjs  (the app's SDK is stubbed; layout needs a look in the real Desktop)
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'

const atom = value => ({ get: () => value, set: next => (value = next) })
const session = { sessionId: 'run-1', storedSessionId: 'stored-1' }
const busyBySession = atom({ 'run-1': true })
globalThis.sdk = {
  COMPOSER_AREAS: { top: 'composer.top' },
  atom,
  host: { state: { busyBySession } },
  jsx: (type, props) => ({ type, props }),
  useComposerSession: () => session,
  useValue: a => a.get()
}

const source = readFileSync(new URL('../desktop/plugin.js', import.meta.url), 'utf8')
const stubbed = source.replace(/^import (\{[^}]+\}) from .+$/gm, 'const $1 = globalThis.sdk')
const plugin = (await import('data:text/javascript,' + encodeURIComponent(stubbed))).default

test('shows the running turn of its own chat only', () => {
  const on = {}
  let slot
  plugin.register({ onEvent: (type, fn) => (on[type] = fn), register: c => (slot = c) })
  const model = (session_id, text) => on['plugin.decision-router.model']({ session_id, payload: { text } })
  const shown = () => slot.render() && slot.render().type()?.props.children

  assert.equal(slot.area, 'composer.top')
  assert.ok(!shown())
  model('other', 'B')
  assert.ok(!shown())
  model('run-1', 'A')
  assert.equal(shown(), 'A')

  busyBySession.set({ 'run-1': false })
  assert.ok(!shown())
  busyBySession.set({ 'run-1': true })
  on['message.start']({ session_id: 'run-1' })
  assert.ok(!shown(), 'the last turn must not show in the next one')

  model('stored-1', 'C')
  assert.equal(shown(), 'C')
  model('stored-1', { not: 'text' })
  assert.ok(!shown())
})
