import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register, SessionRateLimit, ThemeSetArgs, Timer } from 'claude-code'

import type { BandSize, CatState, Mood, UsageState, UsageWindow } from '../types'

import { COLUMNS, FACES, INK, ROWS, animatedSvgOf, cellsOf, frameAt, isFinished } from './cat'
import { setThemeTiers } from './look'
import { makeColors } from './make-colors.js'

const TICK_MS = 80
const NAP_AFTER_MS = 10 * 60 * 1000
const FLOP_FOR_MS = 60 * 1000
const BAR_CELLS = 10
const SIZES: readonly BandSize[] = ['full', 'mini', 'off']

const cat = atom({ plugin: 'tokitty-cat', key: 'cat' } as const, { mood: 'content', detail: '', since: 0 } as CatState, {
  shape: 'cat-1',
})
const size = atom({ plugin: 'tokitty-cat', key: 'size' } as const, 'full' as BandSize)
const usage = atom({ plugin: 'tokitty-cat', key: 'usage' } as const, {} as UsageState)

const LABELS: Record<Mood, { text: string; color: string }> = {
  content: { text: 'CONTENT', color: INK.muted },
  thinking: { text: 'THINKING', color: INK.sky },
  working: { text: 'WORKING', color: INK.green },
  permission: { text: 'NEEDS YOU', color: INK.flag },
  question: { text: 'QUESTION', color: INK.amber },
  done_hop: { text: 'DONE', color: INK.green },
  sleeping: { text: 'NAPPING', color: INK.sleep },
  flopped: { text: 'FLOPPED', color: INK.red },
}

// Tokitty's settings window, dark only: the widget has no light mode.
const { theme, problems } = makeColors({
  label: 'Tokitty',
  only: 'dark',
  roles: { accent: INK.peach, danger: INK.red, success: INK.green, warning: INK.amber, pro: INK.flag },
  dark: {
    gray: {
      anchors: {
        'surface-0': '#17171c',
        'surface-1': '#1c1c22',
        'surface-2': '#25252d',
        'surface-3': '#25252d',
        'text-primary': INK.fg,
        'text-secondary': '#c8c8d0',
        'text-muted': INK.muted,
      },
    },
  },
})
const COLORS: ThemeSetArgs['colors'] = theme

const seconds = (ms: number): string => {
  const s = Math.round(ms / 1000)

  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`
}

// Module state the timer reads without awaiting state reads; a reload
// starts it over, and session.start reads the mood back from $.state.
const live = {
  now: { mood: 'content', detail: '', since: 0 } as CatState,
  tools: 0,
  colorway: 'orange',
  usage: {} as UsageState,
  // Set while a rate-limit window is full: when it resets (null: unknown).
  capped: null as { resetMs: number | null } | null,
  bandId: null as string | null,
  shownGrid: -1,
  timer: null as Timer | null,
}

// While capped the cat stays flopped: only the cap itself (force) moves it.
async function setMood($: EngineInterface, mood: Mood, detail = '', force = false): Promise<void> {
  if (live.capped !== null && !force) {
    return
  }
  if (live.now.mood === mood && live.now.detail === detail) {
    return
  }
  live.now = { mood, detail, since: await $.clock.now() }
  live.shownGrid = -1
  await update($, cat, () => live.now)
}

const clockText = (ms: number): string => {
  const d = new Date(ms)
  try {
    return new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' }).format(d)
  } catch {
    const two = (n: number): string => String(n).padStart(2, '0')

    return `${two(d.getHours())}:${two(d.getMinutes())}`
  }
}

const barColor = (pct: number): string => (pct >= 80 ? INK.red : pct >= 50 ? INK.amber : INK.green)
const TRACK = '#333340'
const percent = (w: UsageWindow): string => `${Math.round(w.pct)}%`

const windowsOf = (u: UsageState): [string, UsageWindow][] => {
  const out: [string, UsageWindow][] = []
  if (u.session !== undefined) {
    out.push(['5h', u.session])
  }
  if (u.week !== undefined) {
    out.push(['7d', u.week])
  }

  return out
}

const compactUsage = (u: UsageState): string => windowsOf(u).map(([name, w]) => `${name} ${percent(w)}`).join(' · ')

async function setUsage($: EngineInterface, next: UsageState): Promise<void> {
  if (JSON.stringify(next) !== JSON.stringify(live.usage)) {
    live.usage = next
    await update($, usage, () => next)
  }
}

// Rate limits only refresh on an API response, and none is sent while capped,
// so the tick (not a measurement) is what lets the cat up when the window resets.
async function uncap($: EngineInterface): Promise<void> {
  live.capped = null
  if (live.now.mood === 'flopped') {
    await setMood($, 'content')
  }
}

async function applyLimits($: EngineInterface, limits: readonly SessionRateLimit[]): Promise<void> {
  const pick = (kind: string): UsageWindow | undefined => {
    const hit = limits.find(limit => limit.kind === kind)

    return hit === undefined
      ? undefined
      : { pct: hit.percentUsed, ...(hit.resetsAt === undefined ? {} : { resetsAt: hit.resetsAt }) }
  }
  const next: UsageState = {}
  const session = pick('five_hour')
  const week = pick('seven_day')
  if (session !== undefined) {
    next.session = session
  }
  if (week !== undefined) {
    next.week = week
  }
  await setUsage($, next)

  const full = limits.filter(limit => limit.percentUsed >= 100)
  if (full.length === 0) {
    if (live.capped !== null) {
      await uncap($)
    }

    return
  }
  const resets = full.map(limit => Date.parse(limit.resetsAt ?? '')).filter(ms => Number.isFinite(ms))
  const resetMs = resets.length === 0 ? null : Math.max(...resets)
  live.capped = { resetMs }
  await setMood($, 'flopped', resetMs === null ? 'capped' : `capped · resets ${clockText(resetMs)}`, true)
}

async function tick($: EngineInterface): Promise<void> {
  const t = await $.clock.now()
  if (live.capped?.resetMs != null && t >= live.capped.resetMs) {
    await uncap($)
    await setUsage($, {})
  }
  const { mood, detail, since } = live.now
  const elapsed = t - since
  if (mood === 'done_hop' && isFinished('done_hop', elapsed)) {
    await setMood($, 'content', detail)
  } else if (mood === 'content' && elapsed > NAP_AFTER_MS) {
    await setMood($, 'sleeping')
  } else if (mood === 'flopped' && live.capped === null && elapsed > FLOP_FOR_MS) {
    await setMood($, 'content')
  }
  if (live.bandId === null) {
    return
  }
  const grid = frameAt(live.now.mood, t - live.now.since)
  if (grid === live.shownGrid) {
    return
  }
  live.shownGrid = grid
  const blit = await $.ui.blit({ requestId: live.bandId, key: 'cat', cells: cellsOf(grid, live.colorway) })
  if (blit.deny !== undefined) {
    live.bandId = null // not mounted any more; the next full draw sets it again
  }
}

export const register: Register = (on, options) => {
  live.colorway = typeof options.colorway === 'string' ? options.colorway : 'orange'

  on('session.start', async ($, e, next) => {
    const stored = await $.store.get('size')
    if (typeof stored === 'string' && (SIZES as readonly string[]).includes(stored)) {
      await update($, size, () => stored as BandSize)
    }
    live.capped = null
    live.usage = await read($, usage)
    await setUsage($, {})
    live.now = await read($, cat)
    if (live.now.since === 0) {
      live.now = { ...live.now, since: await $.clock.now() }
    }

    await $.command.register({
      name: 'kitty',
      description: 'Tokitty band: full (pixel cat), mini (one line) or off',
      argumentHint: '[full|mini|off]',
    })

    const unpainted = problems.find(line => line.startsWith("Desktop won't paint"))
    if (unpainted !== undefined) {
      $.ui.log(`tokitty-cat theme: ${unpainted}`)
    }
    await setThemeTiers($, COLORS)

    // An older build may have no usage figures; the band then shows none.
    try {
      const { rateLimits } = await $.session.usage()
      if (Array.isArray(rateLimits)) {
        await applyLimits($, rateLimits)
      }
    } catch (error) {
      $.ui.log(`tokitty-cat usage not read: ${String(error)}`)
    }

    live.timer?.cancel()
    live.timer = $.clock.every(TICK_MS, () => {
      void tick($)
    })

    return next(e)
  })

  // Observe only. Registered defensively: a build without the event refuses it.
  try {
    on('session.measure', async ($, e, next) => {
      try {
        await applyLimits($, e.rateLimits)
      } catch (error) {
        $.ui.log(`tokitty-cat usage not applied: ${String(error)}`)
      }

      return next(e)
    })
  } catch {
    // no session.measure here: the bars stay hidden
  }

  on('session.end', async ($, e, next) => {
    live.timer?.cancel()
    live.timer = null

    return next(e)
  })

  on('command.run', { command: 'kitty' }, async ($, e) => {
    const asked = e.args.trim().toLowerCase()
    const current = await read($, size)
    const nextSize: BandSize = (SIZES as readonly string[]).includes(asked)
      ? (asked as BandSize)
      : (SIZES[(SIZES.indexOf(current) + 1) % SIZES.length] ?? 'full')
    await update($, size, () => nextSize)
    await $.store.set('size', nextSize)
    live.shownGrid = -1

    return { text: `Tokitty band: ${nextSize}.` }
  })

  on('turn.start', async ($, e, next) => {
    if (e.agentId === undefined) {
      live.tools = 0
      await setMood($, 'thinking')
    }

    return next(e)
  })

  on('turn.step', async function* ($, e, next) {
    if (e.agentId === undefined && live.now.mood !== 'thinking') {
      await setMood($, 'thinking', live.tools > 0 ? `${live.tools} tool call${live.tools === 1 ? '' : 's'} so far` : '')
    }

    return yield* next(e)
  })

  // The verdict is read, never changed: tool.check (unlike tool.call/run)
  // leaves background Bash and live output alone.
  on('tool.check', async ($, e, next) => {
    const verdict = await next(e)
    if (e.agentId !== undefined || e.op !== undefined) {
      return verdict
    }
    if (e.tool === 'AskUserQuestion') {
      await setMood($, 'question', 'waiting on your answer')
    } else if (verdict.decision === 'ask') {
      await setMood($, 'permission', e.tool)
    } else if (verdict.decision === 'allow') {
      live.tools += 1
      await setMood($, 'working', e.tool)
    }

    return verdict
  })

  on('turn.complete', async ($, e, next) => {
    if (e.agentId === undefined) {
      const took = `${seconds(e.durationMs)} · ${live.tools} tool${live.tools === 1 ? '' : 's'}`
      if (e.reason === 'answer') {
        await setMood($, 'done_hop', took)
      } else if (e.reason === 'aborted') {
        await setMood($, 'content', 'interrupted')
      } else {
        await setMood($, 'flopped', e.reason)
      }
    }

    return next(e)
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    const band = await read($, size)
    if (e.props.hasSurvey || band === 'off') {
      if (e.surface === 'terminal') {
        live.bandId = null
      }

      return next(e)
    }
    const state = await read($, cat)
    const reading = await read($, usage)
    const wins = windowsOf(reading)
    const label = LABELS[state.mood]
    // No clock read here: it would redraw the band every tick. The timer
    // blits the frames; a draw shows the last one blitted, or the mood's first.
    const grid = live.shownGrid >= 0 ? live.shownGrid : frameAt(state.mood, 0)

    if (e.surface === 'terminal') {
      const { Box, Text, Raster } = $.ui.resolve(e)
      if (band === 'mini' || e.props.maxRows < ROWS || e.props.bodyColumns < COLUMNS + 16) {
        live.bandId = null

        return (
          <Box>
            <Text color={label.color}>{FACES[state.mood]} </Text>
            <Text bold color={label.color}>
              {label.text}
            </Text>
            {state.detail !== '' && <Text color={INK.dim}> · {state.detail}</Text>}
            {wins.length > 0 && <Text color={INK.dim}> · {compactUsage(reading)}</Text>}
          </Box>
        )
      }
      live.bandId = e.requestId
      live.shownGrid = grid

      return (
        <Box flexDirection="row">
          <Raster key="cat" columns={COLUMNS} rows={ROWS} cells={cellsOf(grid, live.colorway)} />
          <Box flexDirection="column" marginLeft={2} marginTop={ROWS - (wins.length > 0 ? 6 : 5)}>
            <Text bold color={label.color}>
              {label.text}
            </Text>
            <Text color={INK.dim}>{state.detail === '' ? ' ' : state.detail}</Text>
            {wins.length === 0 && <Text> </Text>}
            {wins.map(([name, w]) => {
              const filled = Math.max(0, Math.min(BAR_CELLS, Math.round((w.pct / 100) * BAR_CELLS)))

              return (
                <Box key={name}>
                  <Text color={INK.dim}>{name} </Text>
                  <Text color={barColor(w.pct)}>{'█'.repeat(filled)}</Text>
                  <Text color={TRACK}>{'█'.repeat(BAR_CELLS - filled)}</Text>
                  <Text color={INK.dim}> {percent(w)}</Text>
                </Box>
              )
            })}
            <Text color={INK.dim}>/kitty mini · /kitty off</Text>
          </Box>
        </Box>
      )
    }

    // Desktop, mobile and VS Code draw the mood as one CSS-animated SVG (an
    // image: no isInteractive); the terminal's Raster (and live.bandId) is
    // left alone.
    const { Box, Text, Svg, Progress } = $.ui.resolve(e)
    const scale = band === 'mini' ? 1 : 3

    return (
      <Box flexDirection="row" alignItems="center">
        <Svg source={animatedSvgOf(state.mood, live.colorway, scale)} alt={`Tokitty cat, ${label.text.toLowerCase()}`} />
        <Box flexDirection="column" marginLeft={1}>
          <Text bold color={label.color}>
            {label.text}
          </Text>
          {state.detail !== '' && <Text color={INK.dim}>{state.detail}</Text>}
          {wins.length > 0 && band === 'mini' && <Text color={INK.dim}>{compactUsage(reading)}</Text>}
          {wins.length > 0 && band !== 'mini' && (
            <Box flexDirection="row" gap={2} marginTop={1}>
              {wins.map(([name, w]) => (
                <Progress key={name} label={name} value={w.pct} max={100} valueText={percent(w)} color={barColor(w.pct)} />
              ))}
            </Box>
          )}
        </Box>
      </Box>
    )
  })
}
