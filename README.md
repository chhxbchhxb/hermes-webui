# PR #7686 — before/after UI evidence

- PR head: `7e3d81293d53f66a9648850f9cd767015b70a971`
- Merge base / before: `6880224764e3770ae10b599808fe4bc0263500f4`
- Captured: 2026-12-30
- Browser: headless Chromium, DPR 2

## Method

The fixture uses the real composer markup extracted from `static/index.html`, the complete corresponding `static/style.css`, and the real `_setComposerPrimaryButtonIcon`, `_fitComposerFooter`, and `_scheduleComposerFit` functions extracted from `static/ui.js` at each revision. Action state is applied with the same `data-action`, action class, title/ARIA/tooltip attributes, icon-helper call, and footer-fit pass used by `updateSendBtn()`.

No full WebUI server or live SSE session was started. The fixture is intentionally neutral: it contains no user transcript, workspace files, credentials, or personal data.

## Screenshots

| File | Version | Viewport | State | Result |
|---|---|---|---|---|
| `screenshots/base-desktop-1280-idle.png` | base | 1280×480 | send | 34px icon-only |
| `screenshots/base-desktop-1280-stop.png` | base | 1280×480 | stop | 34px icon-only |
| `screenshots/base-desktop-1280-interrupt.png` | base | 1280×480 | interrupt | 34px icon-only |
| `screenshots/head-desktop-1280-idle.png` | head | 1280×480 | send | unchanged 34px icon-only |
| `screenshots/head-desktop-1280-stop.png` | head | 1280×480 | stop | 70.55×34px `Stop` pill |
| `screenshots/head-desktop-1280-queue.png` | head | 1280×480 | queue | 83.47×34px `Queue` pill |
| `screenshots/head-desktop-1280-interrupt.png` | head | 1280×480 | interrupt | 98.73×34px `Interrupt` pill |
| `screenshots/head-desktop-1280-steer.png` | head | 1280×480 | steer | 77.03×34px `Steer` pill |
| `screenshots/base-mobile-390-idle.png` | base | 390×600 | send | 44px icon-only |
| `screenshots/base-mobile-390-stop.png` | base | 390×600 | stop | 44px icon-only |
| `screenshots/head-mobile-390-idle.png` | head | 390×600 | send | unchanged 44px icon-only |
| `screenshots/head-mobile-390-stop.png` | head | 390×600 | stop | 44px icon-only; label hidden |
| `screenshots/head-mobile-390-interrupt.png` | head | 390×600 | interrupt | 44px icon-only; label hidden |
| `screenshots/base-narrow-320-stop.png` | base | 320×568 | stop | 44px icon-only |
| `screenshots/head-narrow-320-interrupt.png` | head | 320×568 | interrupt | 44px icon-only; label hidden |

All 15 measured scenes have no `.composer-left` horizontal overflow, no button clipping outside the footer, and no page-level horizontal scrolling. See `measurements.json` for the raw values.

At desktop width the busy label is visible. At 390px and 320px the `max-width:640px` rule intentionally hides it, preserving the 44px touch target and neighboring controls.

## Diff and locale statistics

`stats.json` records a reproducible diff/locale audit:

- 20 changed files, +3102/-4 against the merge base.
- 15 top-level locales.
- Only `en` defines the four `composer_action_*` keys; the other 14 locales use the existing English fallback.

## Limits

- Not a live SSE/provider test.
- Hover-tooltip rendering was not captured; automated tests cover the attribute wiring.
- Default light theme only.
- Non-English label rendering was not captured; locale coverage is a source audit.
- The captured footer states are `full`, not `cf-icons` / `cf-burger`.
