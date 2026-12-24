export type Mood =
  | 'content'
  | 'thinking'
  | 'working'
  | 'permission'
  | 'question'
  | 'done_hop'
  | 'sleeping'
  | 'flopped'

/** What the band shows: the mood, a short line beside it, and when it began. */
export type CatState = { mood: Mood; detail: string; since: number }

/** One rate-limit window as the band shows it: how much is used, and when it resets (ISO 8601). */
export type UsageWindow = { pct: number; resetsAt?: string }

/** The engine's five-hour and seven-day windows; a window with no reading is absent. */
export type UsageState = { session?: UsageWindow; week?: UsageWindow }

/** full: the 28x13 pixel cat; mini: one line; off: no row. */
export type BandSize = 'full' | 'mini' | 'off'

declare module 'claude-code' {
  interface PluginState {
    'tokitty-cat': { cat: Shaped<CatState>; size: BandSize; usage: UsageState }
  }
}
