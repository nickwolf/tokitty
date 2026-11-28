# Tokitty cat for Claude Code

<p align="center"><img src="docs/preview.png" alt="The band's eight moods: content, thinking, working, needs you, question, done, napping, flopped" width="600"></p>

A Claude Code mod that puts the Tokitty cat in the band above the prompt, where it acts out the session you're in, plus a dark theme in the widget's colours. It doesn't need the Tokitty app running, and it shows no usage numbers.

The cat thinks while the model is working on a reply, sits at its laptop while a tool runs, raises the magenta flag when Claude Code is waiting on a permission prompt, holds up a question bubble for AskUserQuestion, and does the done hop when the turn ends (with how long it took and how many tools ran). After ten quiet minutes it falls asleep, and a turn that ends in an error flops it for a minute. Subagents don't move it.

In a terminal the cat is the widget's own 28x26 sprite, drawn in half blocks (28 columns by 13 rows) and animated in place. When the band is too short or too narrow for that it drops to a one-line face. The desktop and mobile apps show a still pose for each mood. The theme only paints in the desktop and mobile apps.

## Using it

Mods are an early access feature of Claude Code (2.1.331 or newer). At the prompt of a terminal session:

```
/plugin install tokitty-cat --marketplace nickwolf/tokitty
```

In the desktop app, where `/plugin` doesn't run, click + next to the prompt box, then Plugins, Add marketplace with `nickwolf/tokitty`, then Add plugin. To run it from a checkout instead, start a session with `claude --plugin-dir /path/to/tokitty/claude-code-mod`, or list the folder in `CLAUDE_CODE_PLUGIN_DIRS`.

`/kitty full`, `/kitty mini` and `/kitty off` set the band's size, and the choice is kept across sessions. The coat is the `colorway` option in the config menu, any of Tokitty's colorways in the tabby pattern (orange by default).

After you approve a permission prompt the flag stays up while that tool runs, until the model's next step. It can't yet tell when the prompt was answered.

## Working on it

`hooks/sprites.gen.ts` is generated from `tokitty/sprites.py` by playing each state through `tokitty.animation.simulate_frames` with a fixed seed, so the frames are the ones the widget shows. Regenerate it after changing the art, from the repository root:

```
PYTHONPATH=. python claude-code-mod/scripts/export_sprites.py
```

`claude plugin validate claude-code-mod` checks the manifest and the hooks module, and `claude plugin test claude-code-mod` runs `hooks/cat.test.tsx`. `hooks/make-colors.js` and `hooks/make-colors.d.ts` are Claude Code's theme helper, copied unchanged from its plugin-authoring skill.
