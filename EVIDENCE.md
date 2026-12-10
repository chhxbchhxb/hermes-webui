# PR #9243 screenshot evidence — Settings > Voice, storage refused, engine switched

Captured 2026-12-10 from a real Chromium (Playwright) against a real WebUI
server booted at HEAD `6d04b973b99d47152a5ae5663c42cacf60100d70`.

Scenario (all three conditions hold simultaneously):

1. Settings > Preferences (the Voice fields)
2. `localStorage.setItem` throws `DOMException('QuotaExceededError')`, armed via
   `add_init_script` so hydration cannot write before the refusal
3. TTS engine switched `browser` -> `edge` through the real `onchange`

The browser engine was given a recognisable catalog (`Old Voice` / `New Voice` /
`Third Voice`) so a stale browser-engine list is visible if it appears.

| file | panels.js | selector | raw cache | voice catalog |
| --- | --- | --- | --- | --- |
| `before-fix-voices.png` | #9115 hunk reverted | Edge TTS | `browser` | Old / New / Third Voice (WRONG) |
| `after-fix-voices.png`  | HEAD as-is       | Edge TTS | `browser` | zh-CN-XiaoxiaoNeural ... (RIGHT) |
| `before-fix.png` / `after-fix.png` | same runs, collapsed select | | | |

The refusal note `(not applied in this browser)` is visible in every shot.

`before-fix` was produced by reverting ONLY the `_populateTtsVoices` engine
lookup to `localStorage.getItem('hermes-tts-engine')||'browser'` in a throwaway
worktree, then restoring the file (verified by SHA-256 + `git status`). No
commit touched the PR branch.
