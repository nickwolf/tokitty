// Pure helpers: which frame a mood shows at a moment, and how a frame is
// drawn as terminal cells (half blocks) or as an SVG. No `$` in here.
import type { Mood } from '../types'

import { GRIDS, HEIGHT, PALETTES, STATES, WIDTH } from './sprites.gen'

export const COLUMNS = WIDTH
export const ROWS = Math.ceil(HEIGHT / 2)

/** Tokitty's own colors (settings_style.py, display.py, sprites.py). */
export const INK = {
  bg: '#1c1c22',
  fg: '#f0f0f0',
  dim: '#8a8a92',
  muted: '#aaaab2',
  green: '#4caf6b',
  amber: '#e0a838',
  red: '#e05252',
  flag: '#ff3fa4',
  peach: '#ffb4a8',
  sky: '#9fbedd',
  sleep: '#8fd0e8',
} as const

type Timeline = { loop: boolean; frames: readonly (readonly [number, number])[] }

const timeline = (mood: Mood): Timeline => STATES[mood] as unknown as Timeline

/** Total length of a mood's baked timeline, in ms. */
export const lengthOf = (mood: Mood): number =>
  timeline(mood).frames.reduce((sum, [, ms]) => sum + ms, 0)

/** True once a play-once mood (the done hop) has shown its last frame's hold. */
export const isFinished = (mood: Mood, elapsedMs: number): boolean =>
  !timeline(mood).loop && elapsedMs >= lengthOf(mood)

/** The grid index a mood shows `elapsedMs` after it began. */
export const frameAt = (mood: Mood, elapsedMs: number): number => {
  const { loop, frames } = timeline(mood)
  const total = lengthOf(mood)
  let t = Math.max(0, elapsedMs)
  t = loop ? t % total : Math.min(t, total - 1)
  for (const [grid, ms] of frames) {
    if (t < ms) {
      return grid
    }
    t -= ms
  }

  return frames[frames.length - 1]?.[0] ?? 0
}

export const colorways = (): string[] => Object.keys(PALETTES)

const paletteOf = (colorway: string): Readonly<Record<string, string>> =>
  PALETTES[colorway] ?? PALETTES.orange ?? {}

const gridRows = (grid: number): string[] => (GRIDS[grid] ?? '').split('\n')

const B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/'

/** Standard padded base64 (the runtime's toBase64 is not in TS's lib yet). */
const base64 = (bytes: Uint8Array): string => {
  let out = ''
  for (let i = 0; i < bytes.length; i += 3) {
    const a = bytes[i] ?? 0
    const b = bytes[i + 1] ?? 0
    const c = bytes[i + 2] ?? 0
    const n = (a << 16) | (b << 8) | c
    out += B64[(n >> 18) & 63]! + B64[(n >> 12) & 63]!
    out += i + 1 < bytes.length ? B64[(n >> 6) & 63]! : '='
    out += i + 2 < bytes.length ? B64[n & 63]! : '='
  }

  return out
}

const DEFAULT = 0x01000000
const UPPER = 0x2580 // ▀
const LOWER = 0x2584 // ▄
const SPACE = 0x20

const rgb = (hex: string | undefined): number | null =>
  hex === undefined || hex === '' ? null : parseInt(hex.slice(1), 16)

const cellCache = new Map<string, string>()

/**
 * A grid as Raster cells: each cell is two pixels, the top one the
 * foreground of an upper half block and the bottom one its background.
 */
export const cellsOf = (grid: number, colorway: string): string => {
  const key = `${colorway}:${grid}`
  const hit = cellCache.get(key)
  if (hit !== undefined) {
    return hit
  }
  const palette = paletteOf(colorway)
  const rows = gridRows(grid)
  const words = new Uint32Array(COLUMNS * ROWS * 3)
  for (let r = 0; r < ROWS; r += 1) {
    for (let c = 0; c < COLUMNS; c += 1) {
      const top = rgb(palette[rows[2 * r]?.[c] ?? '.'])
      const bottom = rgb(palette[rows[2 * r + 1]?.[c] ?? '.'])
      const at = (r * COLUMNS + c) * 3
      if (top === null && bottom === null) {
        words.set([SPACE, DEFAULT, DEFAULT], at)
      } else if (top === null) {
        words.set([LOWER, bottom as number, DEFAULT], at)
      } else {
        words.set([UPPER, top, bottom ?? DEFAULT], at)
      }
    }
  }
  const cells = base64(new Uint8Array(words.buffer))
  cellCache.set(key, cells)

  return cells
}

/** A grid as a crisp pixel SVG, one rect per horizontal run of a color. */
export const svgOf = (grid: number, colorway: string, scale = 3): string => {
  const palette = paletteOf(colorway)
  const rows = gridRows(grid)
  const rects: string[] = []
  rows.forEach((row, y) => {
    let x = 0
    while (x < row.length) {
      const ch = row[x] ?? '.'
      let end = x + 1
      while (end < row.length && row[end] === ch) {
        end += 1
      }
      const fill = palette[ch]
      if (fill) {
        rects.push(`<rect x="${x}" y="${y}" width="${end - x}" height="1" fill="${fill}"/>`)
      }
      x = end
    }
  })

  return (
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${WIDTH} ${HEIGHT}" ` +
    `width="${WIDTH * scale}" height="${HEIGHT * scale}" shape-rendering="crispEdges">` +
    rects.join('') +
    '</svg>'
  )
}

/**
 * A grid as one path per color. A run of one color in a row is a box, and the
 * same run in the rows below joins it, so the box is `M x y h w v h h-w z`.
 */
const pathsOf = (rows: readonly string[], palette: Readonly<Record<string, string>>): string => {
  const byColor = new Map<string, string>()
  let open = new Map<string, { y: number; h: number; x: number; w: number; fill: string }>()
  const close = (box: { y: number; h: number; x: number; w: number; fill: string }): void => {
    byColor.set(box.fill, `${byColor.get(box.fill) ?? ''}M${box.x} ${box.y}h${box.w}v${box.h}h-${box.w}z`)
  }
  rows.forEach((row, y) => {
    const next = new Map<string, { y: number; h: number; x: number; w: number; fill: string }>()
    let x = 0
    while (x < row.length) {
      const ch = row[x] ?? '.'
      let end = x + 1
      while (end < row.length && row[end] === ch) {
        end += 1
      }
      const fill = palette[ch]
      if (fill) {
        const id = `${fill}:${x}:${end - x}`
        const above = open.get(id)
        if (above !== undefined) {
          above.h += 1
          open.delete(id)
          next.set(id, above)
        } else {
          next.set(id, { y, h: 1, x, w: end - x, fill })
        }
      }
      x = end
    }
    open.forEach(close)
    open = next
  })
  open.forEach(close)

  return [...byColor].map(([fill, d]) => `<path fill="${fill}" d="${d}"/>`).join('')
}

const pct = (ms: number, total: number): string => `${Math.round((ms / total) * 1e5) / 1e3}%`

const animCache = new Map<string, string>()

/**
 * A mood as one animated SVG: each distinct frame of its timeline drawn once
 * as a group, and CSS steps the groups' opacity at the timeline's boundaries.
 * The mood's first frame is visible in the plain markup, so a surface that
 * strips animation shows a finished picture.
 */
export const animatedSvgOf = (mood: Mood, colorway: string, scale = 3): string => {
  const key = `${mood}:${colorway}:${scale}`
  const hit = animCache.get(key)
  if (hit !== undefined) {
    return hit
  }
  const palette = paletteOf(colorway)
  const { loop, frames } = timeline(mood)
  const total = lengthOf(mood)
  const unique: number[] = []
  for (const [grid] of frames) {
    if (!unique.includes(grid)) {
      unique.push(grid)
    }
  }

  // Pixels every frame agrees on are drawn once, always visible; a frame's
  // group holds only what differs from that.
  const all = unique.map(gridRows)
  const base = (all[0] ?? []).map((row, y) =>
    [...row].map((ch, x) => (palette[ch] && all.every(rows => rows[y]?.[x] === ch) ? ch : '.')).join(''),
  )
  const own = all.map(rows => rows.map((row, y) => [...row].map((ch, x) => (base[y]?.[x] === ch ? '.' : ch)).join('')))

  // Per group, the moments (ms) its visibility flips; the group of the first
  // frame starts visible.
  const flips = unique.map(() => [] as [number, boolean][])
  let at = 0
  let shown = -1
  for (const [grid, ms] of frames) {
    if (grid !== shown) {
      unique.forEach((g, i) => {
        const on = g === grid
        const last = flips[i]?.[flips[i].length - 1]
        if (last === undefined ? on : last[1] !== on) {
          flips[i]?.push([at, on])
        }
      })
      shown = grid
    }
    at += ms
  }

  const css: string[] = ['.f{opacity:0}.f0{opacity:1}']
  const iteration = loop ? 'infinite' : '1 forwards'
  const groups = unique.map((_, i) => {
    const mine = flips[i] ?? []
    if (unique.length > 1) {
      // An unseen group starts hidden; the first flip tells when it appears.
      const steps = mine[0]?.[0] === 0 ? mine : [[0, false] as [number, boolean], ...mine]
      const end = steps[steps.length - 1]?.[1] ?? false
      const body = [...steps, [total, end] as [number, boolean]]
        .map(([ms, on]) => `${pct(ms, total)}{opacity:${on ? 1 : 0}}`)
        .join('')
      css.push(`@keyframes k${i}{${body}}.f${i}{animation:k${i} ${total}ms step-end ${iteration}}`)
    }

    return `<g class="f f${i}">${pathsOf(own[i] ?? [], palette)}</g>`
  })

  const svg =
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${WIDTH} ${HEIGHT}" ` +
    `width="${WIDTH * scale}" height="${HEIGHT * scale}" shape-rendering="crispEdges">` +
    (unique.length > 1 ? `<style>${css.join('')}</style>` : '') +
    `<g>${pathsOf(base, palette)}</g>` +
    groups.join('') +
    '</svg>'
  animCache.set(key, svg)

  return svg
}

/** The one-line cat for a band too short for the pixel one. */
export const FACES: Record<Mood, string> = {
  content: '=^･ω･^=',
  thinking: '=^･ｪ･^= ?',
  working: '=^･ω･^=⌨',
  permission: '=^ﾟДﾟ^=⚑',
  question: '=^･ｪ･^= ?!',
  done_hop: '=^＾ω＾^= ✧',
  sleeping: '=^-ω-^= zZ',
  flopped: '=^×ω×^=',
}
