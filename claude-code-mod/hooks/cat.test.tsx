import { expect, mock, test } from 'claude-code/testing'

const RUN = { origin: { kind: 'composer' }, presentation: { isFullscreen: false, columns: 100 } } as const

// Ends the session so the band's animation timer stops with the test.
const END = { reason: 'other', sessionId: 's1', resume: { id: 's1', command: 'claude --resume s1' } } as const

const BAND = {
  plugin: 'tokitty-cat',
  component: 'AbovePrompt',
  requestId: 'band',
  props: {
    hasSurvey: false,
    isCollapsed: false,
    isWorking: false,
    maxRows: 20,
    bodyColumns: 80,
    scroll: { offset: 0, bodyRows: 20 },
    view: {},
  },
} as const

const label = async (surface: 'terminal' | 'desktop' | 'vscode' | 'mobile', $: any): Promise<string | undefined> => {
  const ui = await $.ui.mount({ ...BAND, surface })
  const found = await ui.find({ type: 'Text', text: /^[A-Z ]+$/ })
  await ui.unmount()

  return found?.text
}

test('the cat follows the turn, on every surface', { timeoutMs: 30_000 }, async ($, on) => {
  const clock = mock.clock(on, { now: 1_000 })
  mock.store(on)
  on('theme.set', () => ({ value: { isDrawn: false, reason: 'test' } }))
  const blits: string[] = []
  on('ui.blit', (_, e) => {
    blits.push(e.requestId)

    return { value: {} }
  })
  on('command.register', () => ({ value: { command: 'kitty' } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.end', (_, e) => ({ sessionId: e.sessionId }))
  on('turn.start', (_, e) => ({ turnId: e.turnId }))
  on('turn.complete', () => ({ text: 'ok', reason: 'answer' }))
  on('tool.check', (_, e) => ({ decision: e.tool === 'Bash' ? 'ask' : 'allow' }))

  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

  for (const surface of ['terminal', 'desktop', 'vscode', 'mobile'] as const) {
    expect(await label(surface, $)).toBe('CONTENT')
  }

  await $.turn.start({ text: 'hi', turnId: 't1' })
  expect(await label('terminal', $)).toBe('THINKING')

  await $.tool.check({ tool: 'Read', input: { file_path: '/x' } })
  expect(await label('desktop', $)).toBe('WORKING')

  await $.tool.check({ tool: 'Bash', input: { command: 'rm -rf /tmp/x' } })
  expect(await label('terminal', $)).toBe('NEEDS YOU')

  // A subagent's end is not the session's.
  await $.turn.complete({ answer: '', durationMs: 10, isAborted: false, turnId: 's', agentId: 'a1', reason: 'answer' })
  expect(await label('terminal', $)).toBe('NEEDS YOU')

  await $.turn.complete({ answer: 'ok', durationMs: 42_000, isAborted: false, turnId: 't1', reason: 'answer' })
  expect(await label('terminal', $)).toBe('DONE')
  for (const surface of ['desktop', 'vscode', 'mobile'] as const) {
    expect(await label(surface, $)).toBe('DONE')
  }

  // The hop plays once, then the cat settles; ten quiet minutes and it naps.
  await clock.advance(5_000)
  expect(await label('terminal', $)).toBe('CONTENT')
  // The pixel cat was animated in place, on the band it was drawn in.
  expect(blits.length).toBeGreaterThan(5)
  expect(blits.every(id => id === 'band')).toBe(true)
  await clock.advance(10 * 60 * 1000 + 500)
  expect(await label('terminal', $)).toBe('NAPPING')

  await $.session.end(END)
})

test('/kitty cycles the band size and off hands the row back', async ($, on) => {
  mock.clock(on, { now: 1_000 })
  mock.store(on)
  on('theme.set', () => ({ value: { isDrawn: false, reason: 'test' } }))
  on('command.register', () => ({ value: { command: 'kitty' } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.end', (_, e) => ({ sessionId: e.sessionId }))
  on('ui.render', ($, e) => {
    const { Text } = $.ui.resolve(e)

    return <Text>engine</Text>
  })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

  expect(await $.command.run({ ...RUN, command: 'kitty', args: 'mini' })).toEqual({ text: 'Tokitty band: mini.' })
  const mini = await $.ui.mount({ ...BAND, surface: 'terminal' })
  expect((await mini.find({ type: 'Text', text: /=\^/ }))?.text).toContain('=^')
  await mini.unmount()

  await $.command.run({ ...RUN, command: 'kitty', args: 'off' })
  const off = await $.ui.mount({ ...BAND, surface: 'terminal' })
  expect((await off.find({ type: 'Text', text: /engine/ }))?.text).toBe('engine')
  await off.unmount()

  await $.session.end(END)
})
