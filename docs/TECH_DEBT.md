# Tracked Tech Debt

Queued structural work that is too large for a single fix. Every entry names
its seam and split order so the next pass can start without re-deriving it.
The queue should shrink over successive audits, not grow.

## Oversized frontend files (cap ~1200 lines, CLAUDE.md)

Guarded by `frontend/src/test/fileSizes.test.ts`: each file below is pinned at
its current length (it may shrink, never grow). When a split lands, lower
(never raise) its ceiling in `RATCHETED`, and delete the entry once the file
fits the base cap.

| File | Lines | Seam / split order |
|---|---|---|
| `pages/games/audio/songFactory.ts` | 1587 | 1. Move the `GENRE_PRESETS` data table and `GenrePreset` type to `songPresets.ts` (pure data; `songFactory.test.ts` guards it). 2. Move the timbre tables (`GENRE_ADSR`, `GENRE_FILTERS`, `INTENSITY_MAPS`, `GENRE_INTENSITY_CATEGORY`, section character/rest helpers) to `genreTimbres.ts`. |
| `pages/games/components/games/lode-runner/LodeRunner.tsx` | 1440 | No tests yet — add a render smoke test first. 1. Move `LodeRunnerHelp` to `LodeRunnerHelp.tsx`. 2. Move the canvas draw helpers (`drawBrickPattern`, `drawDigBlast`, `drawBrickRefill`, `drawBackground`, …) and the `C_*` palette to `lodeRunnerRender.ts`. |
| `pages/games/components/games/dino-runner/DinoRunner.tsx` | 1404 | No tests yet — add a render smoke test first. 1. Move palette/sky/cloud helpers and `renderDinoState` to `dinoRunnerRender.ts` (~450 lines, pure canvas functions). 2. Move `DinoRunnerHelp` to `DinoRunnerHelp.tsx`. |
| `components/account/PortfolioManagement.tsx` | 1304 | Single component. 1. Extract the rebalance status/settings state + fetchers (`fetchStatus`, `hasAnyReserve`, …) into a `usePortfolioRebalance` hook. 2. Split the per-account panel JSX into a child component. Add a render test before moving. |
