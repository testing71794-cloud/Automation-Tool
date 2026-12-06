# Known Issues

| ID | Issue | Impact | Mitigation |
|----|-------|--------|------------|
| KI-01 | Domain tables empty after user clear | Dashboard/coverage show 0 | Restore `portal.pre-clear-20261205-164916.db` or re-import when authorized |
| KI-02 | Settings / Project Tools route missing | Figma token on Figma & Flow only | Phase 10 UI; KB sibling adds gear entry |
| KI-03 | Pipeline JSON not durable in DB | Jobs lost on clean artifact dir | Phase 6 durable job store |
| KI-04 | Pipeline lacks script/execution steps | E2E pipeline incomplete | Phases 6–9 |
| KI-05 | iOS execution environment | Cannot claim iOS pass on Windows-only host | Mac + WDA per README |
| KI-06 | No committed Playwright suite | UI regression manual | Phase 11 |
| KI-07 | Historical on-disk scripts vs empty DB | Script page empty until regen/import | Phase 3 + 9 |

Execution engine issues: treat as **regression** — fix only with evidence; no architectural rewrite.