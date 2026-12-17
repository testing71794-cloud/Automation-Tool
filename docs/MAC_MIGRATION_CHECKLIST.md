# Mac Portal Migration Checklist

Migrate the Mobile Automation Portal from Windows to a **dedicated macOS host** where local ADB, Appium, Xcode, XCUITest, and WebDriverAgent drive multi-device Android and iOS. Windows and remote-Mac Appium remain optional.

Do **not** wipe `data/portal.db` or `data/suite_build/`. Prefer copying the entire workspace; never invent locators or claim Runtime Verified without physical runs.

---

## A. Before leaving Windows

1. Stop the portal (`Stop_Portal.bat`).
2. Backup SQLite:
   - `powershell -File scripts\backup_portal_db.ps1`
   - Confirm a new file under `data/backups/`.
3. Record baseline counts (Dashboard / SQL): projects, approved cases, locators, scripts (Android/iOS), executions, QA clarifications.
4. Note Appium / ADB versions and Apple Developer Team ID (for WDA on Mac).
5. Copy to Mac (preferred): **entire repo folder** including `data/` (`portal.db`, `suite_build/`, `scripts/`, `dfd/`, `apps/`, `reports/`, `backups/`, `config/.env`, local fixtures).
   - Alternate: `git pull` on Mac + copy only `data/` from Windows.
6. Do not start live device sessions from Windows after the cutover copy begins.

---

## B. Mac dependency install

```bash
# From repo root on the Mac
chmod +x Start_Portal.sh Stop_Portal.sh scripts/macos/*.sh
./scripts/macos/setup_portal_host.sh
```

Manual (required for iOS):

| Item | Command / action |
|------|------------------|
| Xcode + CLT | App Store Xcode; `xcode-select --install` |
| Apple team | Xcode → Settings → Accounts; sign WDA / XCUITest runner |
| Trust devices | Plug iPhone(s); Trust This Computer; enable Developer Mode if prompted |
| Android USB | Enable USB debugging; accept RSA fingerprint |
| Verify tools | `adb devices`; `xcrun xctrace list devices`; `appium driver list --installed` |

Optional env (`data/config/.env`):

| Variable | Purpose |
|----------|---------|
| `MAP_ADB_PATH` | Pin a single `adb` binary if multiple SDKs exist |
| `MAP_IOS_DERIVED_DATA_ROOT` | Shared WDA derived-data root (default `data/wda_derived`) |
| `MAP_LEGACY_FIGMA_EXPORT` | Optional path to a legacy Figma JSON (replaces old Windows Downloads hardcode) |
| `IOS_APPIUM_URL` / settings default | Usually `http://127.0.0.1:4723` on local Mac |

---

## C. First start on Mac

1. `./Start_Portal.sh` → http://127.0.0.1:5173 and `/api/health` 200.
2. Settings → **iOS Appium Host**: leave URL **empty** or set `http://127.0.0.1:4723`. Do **not** require a Tailscale remote Mac URL for local execution. SSH user is optional (remote Mac only).
3. Automation Execution → Android: Confirm ADB Bridge + Appium Ready; select connected USB device(s).
4. Automation Execution → iOS: Confirm Local Mac Appium; inventory shows connected iPhone(s) without SSH.
5. Compare project / case / locator / script / execution counts to Windows baseline.

---

## D. Physical validation (after cutover)

Run only with explicit authorization and trusted devices:

1. **Android smoke:** Start 1–3 eligible cases on one USB device; capture `run_id` + reports.
2. **iOS smoke:** After WDA signing works, Start 1–3 cases on one iPhone; capture `run_id`.
3. **Multi-device:** Select 2+ Android UDIDs and/or Android+iOS in parallel; confirm Active Parallel Runs + distinct ports; batch reports when applicable.
4. Mark Runtime Verified **only** after live passes — never from setup alone.

Stop: `./Stop_Portal.sh`.

---

## E. Optional configurations retained

| Mode | When |
|------|------|
| Windows portal + remote Mac iOS | Keep Tailscale/LAN Mac Appium URL + optional SSH user |
| Windows-only Android | `Setup_Windows.bat` / `Start_Portal.bat` unchanged |
| Remote iOS host only | `scripts/macos/setup_ios_host.sh` + `start_ios_appium.sh` |

---

## F. Rollback

1. Stop Mac portal.
2. Restore `data/portal.db` from `data/backups/` (see `docs/DEPLOYMENT_GUIDE.md`).
3. Resume Windows `Start_Portal.bat` if needed.

Live Mac validation status is tracked in `docs/CHECKPOINT.md` / `docs/PENDING_IMPLEMENTATION.md` after physical runs — not claimed by this prep batch alone.
