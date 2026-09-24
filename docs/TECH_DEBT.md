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
| `components/account/PortfolioManagement.tsx` | 1304 | Single component. 1. Extract the rebalance status/settings state + fetchers (`fetchStatus`, `hasAnyReserve`, …) into a `usePortfolioRebalance` hook. 2. Split the per-account panel JSX into a child component. Add a render test before moving. |
