import { expect, mock, test } from 'claude-code/testing'

import { animatedSvgOf, colorways, lengthOf } from './cat'
import { STATES } from './sprites.gen'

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

const MOODS = Object.keys(STATES) as Parameters<typeof animatedSvgOf>[0][]

test('the animated SVG stays under the engine cap for every mood and colorway', () => {
  let max = 0
  let worst = ''
  for (const mood of MOODS) {
    for (const colorway of colorways()) {
      for (const scale of [1, 3]) {
        const svg = animatedSvgOf(mood, colorway, scale)
        if (svg.length > max) {
          max = svg.length
          worst = `${mood}/${colorway}/${scale}`
        }
        expect(svg.length).toBeLessThan(131072)
        expect(svg).not.toMatch(/<image|<!--|CDATA|&|href|--|@import|url\(/)
        // The resting frame shows with no animation: only group 0 is opaque.
        expect(svg).toContain('.f{opacity:0}.f0{opacity:1}')
        expect(svg).toContain(`width="${28 * scale}" height="${26 * scale}"`)
      }
    }
  }
  // Longest found when written: see the README's notes; the cap is 131072.
  expect(max).toBeGreaterThan(0)
  expect(worst).not.toBe('')
  // Memoized: the same string comes back.
  expect(animatedSvgOf('content', 'orange', 3)).toBe(animatedSvgOf('content', 'orange', 3))
  // The hop plays once and holds; the rest loop.
  expect(animatedSvgOf('done_hop', 'orange', 3)).toContain(`${lengthOf('done_hop')}ms step-end 1 forwards`)
  expect(animatedSvgOf('content', 'orange', 3)).toContain('step-end infinite')
})

test('the theme falls back in tiers when the engine refuses a field', async ($, on) => {
  mock.clock(on, { now: 1_000 })
  mock.store(on)
  const tried: string[][] = []
  on('theme.set', (_, e) => {
    tried.push(Object.keys(e).filter(key => (e as Record<string, unknown>)[key] !== undefined))
    if ('sound' in e) {
      return { deny: 'sound is not supported here' }
    }

    return { value: { isDrawn: true, requestId: 'r' } }
  })
  const logs: string[] = []
  on('ui.log', (_, e) => {
    logs.push(e.text)

    return { value: undefined }
  })
  on('command.register', () => ({ value: { command: 'kitty' } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.end', (_, e) => ({ sessionId: e.sessionId }))

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })

  expect(tried).toHaveLength(2)
  expect(tried[0]).toContain('sound')
  expect(tried[1]).not.toContain('sound')
  expect(tried[1]).toContain('style')
  expect(logs.some(line => line.includes('no-sound'))).toBe(true)
  expect(logs.some(line => line.includes('tier full refused'))).toBe(true)

  await $.session.end(END)
})

const limits = (five: number, resetsAt?: string) => [
  { kind: 'five_hour', percentUsed: five, ...(resetsAt === undefined ? {} : { resetsAt }) },
  { kind: 'seven_day', percentUsed: 18, resetsAt: '2030-01-01T00:00:00Z' },
]

const measure = ($: any, rateLimits: unknown[]) =>
  $.session.measure({ context: { percent: 10 }, rateLimits, changed: ['rateLimits'] })

const usageTest = async ($: any, on: any) => {
  const clock = mock.clock(on, { now: 1_000_000 })
  mock.store(on)
  on('theme.set', () => ({ value: { isDrawn: false, reason: 'test' } }))
  on('command.register', () => ({ value: { command: 'kitty' } }))
  on('session.start', (_: any, e: any) => ({ cwd: e.cwd }))
  on('session.end', (_: any, e: any) => ({ sessionId: e.sessionId }))
  on('ui.blit', () => ({ value: {} }))
  on('session.measure', (_: any, e: any) => ({ changed: e.changed }))
  on('turn.start', (_: any, e: any) => ({ turnId: e.turnId }))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })

  return clock
}

test('usage bars show only with a reading', async ($, on) => {
  await usageTest($, on)
  const texts = async (surface: 'terminal' | 'desktop') => {
    const ui = await $.ui.mount({ ...BAND, surface })
    const all = (await ui.findAll({ type: 'Text' })).map((t: any) => t.text).join('|')
    await ui.unmount()

    return all
  }

  await measure($, [])
  expect(await texts('terminal')).not.toMatch(/5h|7d/)
  expect(await texts('desktop')).not.toMatch(/5h|7d/)

  await measure($, limits(42))
  expect(await texts('terminal')).toMatch(/5h/)
  expect(await texts('terminal')).toMatch(/42%/)
  expect(await texts('terminal')).toMatch(/7d/)
  expect(await texts('desktop')).toMatch(/5h/)
  expect(await texts('desktop')).toMatch(/42%/)

  await measure($, [])
  expect(await texts('terminal')).not.toMatch(/5h|7d/)

  await $.session.end(END)
})

test('a full window flops the cat until it resets', async ($, on) => {
  const clock = await usageTest($, on)
  const resetsAt = new Date(clock.now() + 5 * 60_000).toISOString()

  await measure($, limits(100, resetsAt))
  expect(await label('terminal', $)).toBe('FLOPPED')

  // Neither the one-minute flop timeout nor a new turn lets it up.
  await clock.advance(90_000)
  expect(await label('terminal', $)).toBe('FLOPPED')
  await $.turn.start({ text: 'hi', turnId: 't1' })
  expect(await label('desktop', $)).toBe('FLOPPED')
  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  expect((await ui.find({ type: 'Text', text: /capped/ }))?.text).toContain('capped')
  await ui.unmount()

  // Nothing is sent while capped, so the clock passing the reset ends it.
  await clock.advance(5 * 60_000)
  expect(await label('terminal', $)).toBe('CONTENT')

  // A measurement below the cap also lets it up.
  await measure($, limits(100, new Date(clock.now() + 3_600_000).toISOString()))
  expect(await label('terminal', $)).toBe('FLOPPED')
  await measure($, limits(60))
  expect(await label('terminal', $)).toBe('CONTENT')

  await $.session.end(END)
})
