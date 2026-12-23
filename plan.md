# Plan — Indonesian Number Formats for Superset 6.1.0

## Goal
Apply a small, reusable patch on top of the `6.1.0` tag to replace English compact number suffixes with Indonesian ones (`rb`, `jt`, `M`, `T`).

## Steps

### Phase 1 — Explore current source (in progress)
- [x] Create agent.md & plan.md
- [ ] Inspect `superset-frontend/src/setup/setupFormatters.ts` — locate SMART_NUMBER / SMART_NUMBER_SIGNED definitions
- [ ] Inspect `superset-frontend/packages/superset-ui-core/src/number-format/factories/createD3NumberFormatter.ts` (optional)

### Phase 2 — Create the patch
- [ ] Edit `setupFormatters.ts` to remap compact suffixes:
  - thousands → `rb` (or `ribu`)
  - millions → `jt` (or `juta`)
  - billions → `M` (or `miliar`)
  - trillions → `T` (or `triliun`)
- [ ] (Optional) Patch `createD3NumberFormatter.ts` if D3 SI formats are used in charts
- [ ] Generate reusable patch: `git diff > id-number-format.patch`

### Phase 3 — Build for Docker
- [ ] Run `docker build --build-arg BUILD_TRANSLATIONS=true -t superset-id:6.1.0 .`
- [ ] Verify image builds without errors

### Phase 4 — Deploy config
- [ ] Swap `apache/superset:6.1.0` → `superset-id:6.1.0` in docker-compose.yml
- [ ] Ensure `superset_config.py` has Indonesian locale + D3_FORMAT settings

### Phase 5 — Native install (later)
- [ ] Re-apply patch or use the patched repo
- [ ] `cd superset-frontend && npm ci && npm run build`
- [ ] `pip install .`

## Suffix map (TBD — confirm preference)
| English | Indonesian (short) | Indonesian (full) |
|---------|-------------------|--------------------|
| K       | rb                | ribu               |
| M       | jt                | juta               |
| B       | M                 | miliar             |
| T       | T                 | triliun            |
