// What the theme adds beyond colors (sound, chat style, a still ground), and
// the tiered set that lets a build which refuses a field keep the rest.
import type { ThemeSetArgs, ThemeSound, ThemeStyle } from 'claude-code'

/** Tokitty's settings palette (settings_style.py). */
const PALETTE = {
  rail: '#17171c',
  bg: '#1c1c22',
  surface: '#25252d',
  border: '#393943',
  fg: '#f0f0f0',
  muted: '#aaaab2',
  accentBg: '#3a1620',
  accentFg: '#ffb4a8',
  accentBorder: '#7a3a44',
} as const

/** Tokitty's card look for the conversation: opaque rows, so they read over any ground. */
export const STYLE: ThemeStyle = {
  UserMessage: {
    backgroundColor: PALETTE.accentBg,
    color: PALETTE.accentFg,
    borderColor: PALETTE.accentBorder,
    borderWidth: 1,
    radius: 10,
    paddingX: 12,
    paddingY: 10,
  },
  AssistantMessage: {
    backgroundColor: PALETTE.surface,
    color: PALETTE.fg,
    borderColor: PALETTE.border,
    borderWidth: 1,
    radius: 10,
    paddingX: 12,
    paddingY: 10,
  },
  ToolUse: {
    backgroundColor: PALETTE.bg,
    color: PALETTE.muted,
    fontFamily: ['code'],
    borderColor: PALETTE.border,
    borderWidth: 1,
    radius: 8,
    paddingX: 8,
  },
}

/** Quiet, sparse cues; no `tool` cue, which would fire constantly. */
export const SOUND: ThemeSound = {
  cues: {
    // One soft low tick.
    send: { layers: [{ wave: 'triangle', notes: ['C4'], gain: 0.18, attack: 0.005, release: 0.12 }] },
    // A small rising two-note bell: a happy little chirp.
    done: { layers: [{ wave: 'bell', notes: ['E5', 'A5'], step: 0.09, gain: 0.2, release: 0.5 }], reverb: 0.1 },
    // A gentle "mrrp?": two notes with an upward glide.
    ask: { layers: [{ wave: 'sine', notes: ['G4', 'B4'], step: 0.1, glide: 2, gain: 0.25, attack: 0.02, release: 0.3 }] },
    // Soft and descending.
    error: { layers: [{ wave: 'sine', notes: ['E4', 'B3'], step: 0.14, gain: 0.22, attack: 0.01, release: 0.45 }] },
  },
}

/** Everything but `colors`: tokitty's ground, chat style and cues. */
export const EXTRAS: Pick<ThemeSetArgs, 'backdrop' | 'style' | 'sound'> = {
  backdrop: { color: PALETTE.rail },
  style: STYLE,
  sound: SOUND,
}

type ThemeHost = {
  theme: { set: (args: ThemeSetArgs) => Promise<unknown> }
  ui: { log: (text: string) => unknown }
}

/**
 * Sets the look in tiers, since an older engine refuses a field it doesn't
 * know and sets nothing: everything, then without sound, then without style
 * as well, then colors alone. Logs the tier that landed and each failure.
 * Resolves the tier's name, or `none` when even the colors were refused.
 */
export async function setThemeTiers($: ThemeHost, colors: ThemeSetArgs['colors']): Promise<string> {
  const { sound, style, ...ground } = EXTRAS
  const tiers: [string, ThemeSetArgs][] = [
    ['full', { colors, ...ground, style, sound }],
    ['no-sound', { colors, ...ground, style }],
    ['no-style', { colors, ...ground }],
    ['colors-only', { colors }],
  ]
  for (const [name, args] of tiers) {
    try {
      await $.theme.set(args)
      await $.ui.log(`tokitty-cat theme set: ${name}`)

      return name
    } catch (error) {
      await $.ui.log(`tokitty-cat theme tier ${name} refused: ${String(error)}`)
    }
  }

  return 'none'
}
