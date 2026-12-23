# Superset 6.1.0 — Indonesian Number Format Agent

## Context
We are patching Apache Superset 6.1.0 to use **Indonesian compact number suffixes**:
- `rb` / `ribu` for thousands (thousand)
- `jt` / `juta` for millions (million)
- `M` / `miliar` for billions (billion)
- `T` / `triliun` for trillions

## Files to patch
1. **`superset-frontend/src/setup/setupFormatters.ts`** — Override `NumberFormats.SMART_NUMBER` and `SMART_NUMBER_SIGNED` with Indonesian suffixes (`rb`, `jt`, `M`, `T`).
2. **(Optional)** `superset-frontend/packages/superset-ui-core/src/number-format/factories/createD3NumberFormatter.ts` — Remap D3 SI trailing letters: `k`→`rb`, `M`→`jt`, `G`/`B`→`M`.

## Build targets
- **Docker (now):** `docker build -t superset-id:6.1.0 .` → swap image in docker-compose.yml
- **Native (later):** `npm ci && npm run build` then `pip install .`

## Rules
- Keep the patch as a reusable diff (`id-number-format.patch`) so future upgrades are trivial.
- Always keep `D3_FORMAT` config with Indonesian locale (`decimal: ","`, `thousands: "."`, `grouping: [3]`).
- Do not modify anything outside the number-formatting files.
