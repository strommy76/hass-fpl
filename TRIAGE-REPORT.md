# TRIAGE-REPORT (hass-fpl, 2026-11-29) — report only, nothing removed

Doctrine read: agent-config AGENTS.md (Axiom 4, Preamble admission test, n, p, r). hass-fpl has no PROJECT-CONFIG.md; README/CONTRIBUTING read. Default branch is `master` (not `main`); HEAD c1d857e.
Method: `uv sync` (uv.lock), tests run with `python -m unittest` (pytest is not a declared dependency; CI workflows run only `black --check`, no tests). Mutations were applied to a scratch copy (outside the checkout), never to the repo; scratch copy diffed identical to the repo after the last mutation.

## (a) Counts
| Class | Count |
|---|---|
| (A) tests LIVE | 15 |
| (A) tests OBSOLETE | 0 |
| (A) tests REDUNDANT | 5 |
| (B) guards PHANTOM | 3 (+ every guard in dead `aws_srp.py`, see C) |
| (B) guards LIVE (boundary) | 13 listed in (d) |
| (C) features with no live caller | 8 items (TestSensor.py, sensor_test.py, aws_srp.py + exceptions, FplData, get_device_info, async_get_open_accounts, const.py unused constants, last_reset_not_use) |
| (D) scripts LIVE / PROVENANCE / OBSOLETE / TEST-ONLY | 2 / 0 / 1 / 0 |

## (b) Removal candidates (with evidence)

### Tests: REDUNDANT (each mutation it catches also fails another test)
Mutation numbers: M0 `max(-net,0.0)`->`0.0`; M1 `max(net,0.0)`->`net`; M2 channel branch `return delivered, received` -> net split; M16 `== expected_end`->`!=`; M17 closing interval `target_date+1d`->`target_date`; M33 drop `readTime is not None` guard in `_is_hourly_day_complete`; M11 `if return_stats and return_sum > 0`->`if False`; M25-27 window/`first`/`yesterday` range edits; M19/M20 resume-date edits (see mutate output in session).
- `tests/test_fpl_data_update_coordinator.py` `test_splits_net_on_sign_without_channels`: fails only for M0, M1; `test_appends_only_hours_after_last_published_hour` also fails for both.
- `…::test_uses_meter_channels_for_mixed_hour`: fails only for M2; `test_accepts_channel_rounding_within_tolerance` and `test_first_publish_starts_sums_at_zero` also fail for M2.
- `…::HourlyCompletionTests::test_requires_closing_interval_but_allows_zero_usage`: fails for M16, M17, M33; the scheduling tests (`test_incomplete_day_stops_run…`, `test_resumes_after_last_published_day`, `test_backfills_window…`) fail for all three. Its "allows zero usage" clause is not evidenced: mutating the completeness check to also require `kwhActual` truthy survived the whole suite (hour 21 is 0.0 in fixtures but the closing hour is non-zero).
- `…::test_resumes_after_last_published_day` and `…::test_resumes_correctly_in_standard_time`: each fails for exactly M17, M19, M20, M26, M27; `test_incomplete_day_stops_run_and_next_update_resumes_it` fails for all of those plus others. Both are redundant to it (and to each other). The standard-time test does not discriminate DST handling: replacing `last_end.astimezone(FPL_TIMEZONE).date()` with `last_end.date()` (M18) survives the full suite.
- `tests/test_budget_billing.py` none redundant.

### Dead code (C) — removal candidates
Proof is `grep -rn` over the repo; no non-self reference exists.
- `custom_components/fpl/TestSensor.py` (whole file): class `TestSensor`, referenced nowhere (only its own definition). Also uses `pprint` of coordinator data. Dead.
- `custom_components/fpl/sensor_test.py` (whole file): second `TestSensor`, referenced nowhere; contains `print()` debug. Dead.
- `custom_components/fpl/aws_srp.py` (whole file, 323 lines): imported by nothing (`grep -rniE "srp|aws_srp|boto|pycognito"` hits only the file itself and `exceptions.py` text). It imports `boto3` and `six`, neither in `manifest.json` requirements or `pyproject.toml`, so it could not even import in HA. Its guards (L122, L160, L174, L281, L287, L321) are all in dead code. With it, `exceptions.py` `WarrantException`, `ForceChangePasswordException`, `TokenVerificationException`, `NoTerrytoryAvailableException` have no live user (`exceptions.py:4-17`; only `aws_srp.py:15` imports one).
- `custom_components/fpl/__init__.py:44-60` class `FplData` (+ `MIN_TIME_BETWEEN_UPDATES` L29, `Throttle` import L11): never instantiated; its body calls `self.client.get_data()`, which does not exist on `FplApi`. Dead.
- `custom_components/fpl/__init__.py:34` `get_device_info()`: no caller.
- `custom_components/fpl/fplapi.py:129` `async_get_open_accounts()`: no caller (and calls `self.initialize()` without `await`, so it could not work).
- `custom_components/fpl/const.py`: unused constants `REQUIRED_FILES` (L13), `BINARY_SENSOR` (L25), `SWITCH` (L27), `BINARY_SENSOR_DEVICE_CLASS` (L31), `DEFAULT_NAME` (L34), `LOGIN_RESULT_UNAUTHORIZED` (L55); `PLATFORMS` is assigned twice (L12, L28).
- `custom_components/fpl/fplEntity.py:82` `last_reset_not_use`: name says unused; no caller.

No test reaches any item above except via import side effects: none of the tests import these.

### Guards: PHANTOM (state needs a second, independent failure)
- `fplDataUpdateCoordinator.py:295-297` `getattr(self.api, "logout", None)` / `if logout is not None`: the only constructor call (`__init__.py:84`) passes `FplApi`, which always defines `logout` (`fplapi.py:134`). Reaching the `None` branch needs a non-`FplApi` client; only the test double (`SimpleNamespace` in `make_coordinator`) does. Test-shaped guard. Mutation `getattr`->`self.api.logout` breaks 6 scheduling tests only because the double lacks `logout`, not because of any real input.
- `fplDataUpdateCoordinator.py:113` `float(rows[0]["sum"] or 0.0)`: the recorder rows are written only by `async_add_external_statistics` in this file, always with `sum` set. A `None` sum needs manual DB edit or recorder corruption. Mutation removing `or 0.0` survives the full suite (no test reaches it).
- `sensor_ApplianceUsageSensor.py:19` and `:60` `assert self.CATEGORY_NAME is not None`: all 18 subclasses in `sensor_ApplianceUsageSensor.py` set `CATEGORY_NAME` as a class attribute and are registered statically in `sensor.py`; reaching it needs a coding error (a new subclass that skips the attribute), which no input reaches at runtime.

### Scripts (D) — OBSOLETE
- `.devcontainer/custom_component_helper`: referenced nowhere (`grep -rn custom_component_helper` over `.devcontainer .vscode .github CONTRIBUTING.md README.md` returns nothing). `.devcontainer/README.md:35-39` documents a task "Start Home Assistant on port 8124" that no longer exists in `.vscode/tasks.json` (only `scripts/develop`, port 8123, remains). Superseded by `scripts/develop`. `.devcontainer/configuration.yaml` is referenced only by this script (`cp -f .devcontainer/configuration.yaml /config`) and is removable with it; `.devcontainer/README.md:29-50` is stale (also describes "Upgrade/Set Home Assistant Version" tasks that are not in tasks.json). The README text is documentation, not an immutable record.

## (c) UNCONFIRMED and NOT RUN
- UNCONFIRMED: `scripts/setup` (LIVE via `.devcontainer/devcontainer.json:4` postCreateCommand) runs `pip install --requirement requirements.txt`, but no `requirements.txt` exists in the repo, so it fails at devcontainer build. I could not run a devcontainer here to confirm the failure end to end; the missing file is confirmed by `git ls-files`.
- UNCONFIRMED: `FplNorthwestRegionApiClient.py` (664 lines) and the remaining `FplMainRegionApiClient.py` parsing paths have no tests. Their guards read utility API responses (boundary, LIVE by rule) so none were classified PHANTOM; I did not trace each one individually.
- UNCONFIRMED: other sensor modules (`sensor_*`) have no tests; their `if not data` / `is None` checks sit on coordinator data fed by API responses (boundary). Not individually traced.
- NOT RUN: none of the 20 tests needs hardware, a host service, a secret or a live account (all use mocks). No live utility or Home Assistant call was made. `scripts/develop` (starts a live Home Assistant) was not executed.
- Coverage gaps found by mutation (guards/behaviour with no failing test): `now.hour < HOURLY_USAGE_START_HOUR` skip (M21), `INCOMPLETE_DAY_GRACE_DAYS` 2->3 (M23), `HOURLY_USAGE_BACKFILL_DAYS` value (M25; the test imports the constant, so it re-derives its expectation from the implementation under test, per direction r), `normalized.sort` (M14), `if read_time is None: continue` in the publisher (M32), `raise UpdateFailed() from exception` (M36), `asyncio.sleep(1)` throttle (M35), second-request `status == 200` check and `defered_amount` re-set in `__getBBL_async` (M42, M43), `DeferedAmountSensor` `budget_bill` check (M49), DST/UTC date in resume (M18). These are findings, not removal candidates.

## (d) LIVE items (one line each)
Tests (15):
- `test_budget_billing::test_get_bbl_async_computes_projected_and_deferred_amounts`: fails for M37-41, M47 (BBL arithmetic on API data).
- `…::test_get_bbl_async_handles_partial_failure_gracefully`: unique failure for "graph non-200 clears premise data".
- `…::test_get_data_orders_energy_usage_before_budget_billing`: only test calling `update()`; fails when BBL gets `{}` instead of energy data.
- `…::test_budget_billing_sensors_populate_correctly`: fails for M48, M50-M52.
- `…::test_budget_billing_sensors_graceful_when_not_enrolled`: unique failure when the non-budget fallback is removed.
- `test_fpl_data_update_coordinator::test_falls_back_to_net_when_channels_disagree`: unique for M3.
- `…::test_accepts_channel_rounding_within_tolerance`: unique for M4 (tolerance).
- `…::test_first_publish_starts_sums_at_zero`: unique for unit_class/metadata mutation.
- `…::test_appends_only_hours_after_last_published_hour`: unique for the append-only comparisons (M6-9, M15).
- `…::test_no_return_statistic_for_accounts_that_never_exported`: unique for `return_sum > 0` -> `True`.
- `…::test_keeps_return_series_continuous_on_days_without_export`: unique for "only publish return when new exports".
- `…::test_backfills_window_when_nothing_published`: unique for `oldest` +1 day.
- `…::test_up_to_date_fetches_nothing`: unique for publishing when `all_hourly` is empty.
- `…::test_incomplete_day_stops_run_and_next_update_resumes_it`: unique for grace days 2->1 and the `break`.
- `…::test_publishes_available_hours_of_day_past_grace_period`: unique for "always break within grace" mutation.

Guards on boundary input (LIVE, kept):
- `fplDataUpdateCoordinator.py:58-61` `readTime is not None` in `_is_hourly_day_complete` (FPL API rows; M33 caught).
- `:78-93` `_hour_import_export` None checks and channel/net disagreement fallback (FPL API fields).
- `:132-133` skip row without `readTime` (FPL API).
- `:146-147` `cost is not None` (FPL API).
- `:150-151` `net is None` (FPL API).
- `:215-226` `except Exception` -> `hourly = []` on the hourly request (utility API/Cloudflare).
- `fplapi.py:62-68` territory `len == 0` default (utility API).
- `FplMainRegionApiClient.py:22-51` `_parse_daily_read_time`, `_find_daily_usage_row`, `_usage_block_ok` (utility API JSON).
- `FplMainRegionApiClient.py` `update()`/`__getBBL_async` `.get()`/status/`try` wrappers (utility API).
- `sensor_ApplianceUsageSensor.py:27,38,42,68,79,83` `if not appliance_usage`, `categories or []`, missing dates (utility API).
- `sensor_DailyUsageSensor.py:12,19,52…` `if not data`, `read_time is None` (utility API via coordinator).
- `fplEntity.py:64-70` `getData` None checks (coordinator.data is None when the first refresh fails).
- `config_flow.py:71,86` duplicate-entry and manual-account checks (user input).

Scripts:
- `scripts/develop`: LIVE (README.md:118-130, `.vscode/tasks.json`).
- `scripts/setup`: LIVE (`.devcontainer/devcontainer.json:4`) but references missing `requirements.txt` (see c).

## (e) Suite counts
`uv sync` then `python -m unittest tests/test_budget_billing.py tests/test_fpl_data_update_coordinator.py` (Python 3.13.2, HA >= 2025.9.3): **20 run, 20 passed, 0 failed, 0 skipped, 0 NOT RUN.**
Classification of the 20: LIVE 15, REDUNDANT 5, OBSOLETE 0.
Redundant: `test_splits_net_on_sign_without_channels`, `test_uses_meter_channels_for_mixed_hour`, `test_requires_closing_interval_but_allows_zero_usage`, `test_resumes_after_last_published_day`, `test_resumes_correctly_in_standard_time`.
Mutation runs: 61 mutations of real source in the scratch copy (3 no-ops/equivalent excluded from conclusions: `return None`->`return`, an ambiguous-match skip, a no-op edit).
