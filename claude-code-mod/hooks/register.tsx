import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register, ThemeSetArgs, Timer } from 'claude-code'

import type { BandSize, CatState, Mood } from '../types'

import { COLUMNS, FACES, INK, ROWS, cellsOf, frameAt, isFinished, svgOf } from './cat'
import { makeColors } from './make-colors.js'

const TICK_MS = 80
const NAP_AFTER_MS = 10 * 60 * 1000
const FLOP_FOR_MS = 60 * 1000
const SIZES: readonly BandSize[] = ['full', 'mini', 'off']

const cat = atom({ plugin: 'tokitty-cat', key: 'cat' } as const, { mood: 'content', detail: '', since: 0 } as CatState, {
  shape: 'cat-1',
})
const size = atom({ plugin: 'tokitty-cat', key: 'size' } as const, 'full' as BandSize)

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
const LOOK: ThemeSetArgs = { colors: theme }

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
  bandId: null as string | null,
  shownGrid: -1,
  timer: null as Timer | null,
}

async function setMood($: EngineInterface, mood: Mood, detail = ''): Promise<void> {
  if (live.now.mood === mood && live.now.detail === detail) {
    return
  }
  live.now = { mood, detail, since: await $.clock.now() }
  live.shownGrid = -1
  await update($, cat, () => live.now)
}

async function tick($: EngineInterface): Promise<void> {
  const t = await $.clock.now()
  const { mood, detail, since } = live.now
  const elapsed = t - since
  if (mood === 'done_hop' && isFinished('done_hop', elapsed)) {
    await setMood($, 'content', detail)
  } else if (mood === 'content' && elapsed > NAP_AFTER_MS) {
    await setMood($, 'sleeping')
  } else if (mood === 'flopped' && elapsed > FLOP_FOR_MS) {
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
    try {
      await $.theme.set(LOOK)
    } catch (error) {
      $.ui.log(`tokitty-cat theme not set: ${String(error)}`)
    }

    live.timer?.cancel()
    live.timer = $.clock.every(TICK_MS, () => {
      void tick($)
    })

    return next(e)
  })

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
          </Box>
        )
      }
      live.bandId = e.requestId
      live.shownGrid = grid

      return (
        <Box flexDirection="row">
          <Raster key="cat" columns={COLUMNS} rows={ROWS} cells={cellsOf(grid, live.colorway)} />
          <Box flexDirection="column" marginLeft={2} marginTop={ROWS - 5}>
            <Text bold color={label.color}>
              {label.text}
            </Text>
            <Text color={INK.dim}>{state.detail === '' ? ' ' : state.detail}</Text>
            <Text> </Text>
            <Text color={INK.dim}>/kitty mini · /kitty off</Text>
          </Box>
        </Box>
      )
    }

    // Desktop and mobile draw a still pose per mood; the terminal's Raster
    // (and live.bandId) is left alone.
    const { Box, Text, Svg } = $.ui.resolve(e)
    const scale = band === 'mini' ? 1 : 3

    return (
      <Box flexDirection="row" alignItems="center">
        <Svg source={svgOf(grid, live.colorway, scale)} alt={`Tokitty cat, ${label.text.toLowerCase()}`} />
        <Box flexDirection="column" marginLeft={1}>
          <Text bold color={label.color}>
            {label.text}
          </Text>
          {state.detail !== '' && <Text color={INK.dim}>{state.detail}</Text>}
        </Box>
      </Box>
    )
  })
}
