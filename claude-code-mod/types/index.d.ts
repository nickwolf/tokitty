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

/** full: the 28x13 pixel cat; mini: one line; off: no row. */
export type BandSize = 'full' | 'mini' | 'off'

declare module 'claude-code' {
  interface PluginState {
    'tokitty-cat': { cat: Shaped<CatState>; size: BandSize }
  }
}
