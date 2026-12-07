---
description: Protected Appium execution and navigation modules — extend only
---

# Protected Execution Surface

Applies to: `backend/app/services/executor.py`, `backend/app/automation/**`, `backend/app/services/devices.py`.

- Treat session lifecycle, DFD navigation (`nav.py`), pytest worker (`executor.py`), device locking/preflight (`devices.py`), and report finalize-before-quit as production-critical.
- Do not rewrite protected modules, remove recovery paths, or alter pass/fail semantics.
- Integrate generated-script execution via a compatible additive adapter service and existing `/api/execution/*` and device lock/preflight APIs — never build an incompatible duplicate runner.
