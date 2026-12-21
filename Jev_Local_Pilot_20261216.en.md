# Jev Local Delegation Pilot Results (2026-12-16)

> 한국어: [Jev_Local_Pilot_20261216.md](Jev_Local_Pilot_20261216.md)

Structure: **a stronger model designs the work (task card and tests first) → Jev assigns `jev_tier: L` to local Qwen4 → a parent-role verifier checks it directly (visible tests, hidden tests, allowed-file scope, full suite) → one local retry on failure → escalation to F (stronger model) if it still fails**.

## Summary

| Item | Result |
|---|---|
| Tasks | 12 (4 easy, 4 lower-intermediate, 4 intermediate) |
| Jev assignment | All 13 assignments were `로컬(L 등급)` → Qwen4-35B-A3B |
| First-attempt pass | **11/12** |
| Pass after local retry | **12/12** (0 escalations) |
| Edits outside allowed files | 0 |
| Child runtime | Median about 16 seconds (5–56 seconds; one retry took 140 seconds) |
| End-to-end time per delegation | Median about 34 seconds (including the relay main turn) |

## By task

| ID | Level | Task | First attempt | Final | Child calls / time | Files changed |
|---|---|---|---|---|---|---|
| T01 | Easy | `format_currency` (thousands separators, rounding, negatives) | ✅ | ✅ | 12 / 19 s | util.py |
| T02 | Easy | Write `parse_date` tests | ✅ | ✅ | 19 / 56 s | tests/test_dates.py (all 3 mutants detected) |
| T03 | Easy | `--version` option | ✅ | ✅ | 8 / 7 s | cli.py |
| T04 | Easy | Rename `calc_total` → `total_amount` across 3 files + deprecated alias | ❌ | ✅ (retry) | 9 / 14 s → 25 / 140 s | report.py, cli.py, test_report.py |
| T05 | Lower-intermediate | CSV memo column, missing-column and empty-value validation (line numbers) | ✅ | ✅ | 11 / 22 s | models.py, parser.py |
| T06 | Lower-intermediate | `monthly_summary` (monthly totals, category filter) | ✅ | ✅ | 13 / 11 s | report.py |
| T07 | Lower-intermediate | `export_json` | ✅ | ✅ | 13 / 16 s | export.py (new) |
| T08 | Lower-intermediate | `load_config` (copy defaults, validate keys and values) | ✅ | ✅ | 12 / 26 s | config.py (new) |
| T09 | Intermediate | `over_budget` (sort by overage, tie handling) | ✅ | ✅ | 6 / 6 s | report.py |
| T10 | Intermediate | `summary` subcommand (month validation, exit codes) | ✅ | ✅ | 13 / 15 s | cli.py |
| T11 | Intermediate | `find_duplicates` (chained groups, ordering rules) | ✅ | ✅ | 15 / 24 s | dedupe.py (new) |
| T12 | Intermediate | Refactor duplicated CSV writing (byte-identical output) | ✅ | ✅ | 6 / 5 s | report.py |

T04 failed on its first attempt because Qwen4 added a test for the deprecated alias to `tests/test_report.py`, which triggered a hidden check that no test file may still mention `calc_total`. This was closer to a design-side issue: the hidden check was stricter than the card wording ("do not call it inside the package"). Qwen4 fixed it after the retry guidance.

## Stronger-model diff review (Opus)

No functional bugs were found. Notes:
- T04: `warnings.warn(...)` lacks `stacklevel=2`, so the warning points to report.py rather than the caller.
- T07: two-decimal amount formatting follows Decimal's default (banker's rounding). The card did not specify a rounding rule.
- T07, T08, T11: new files do not end with a newline.
- T08: adds two unrequested checks (error if the JSON top level is not an object, or if budgets is not an object). These are input-boundary checks and are harmless.

## Interpretation and limits

- These were **small repository tasks touching 1–3 files after the design was fixed**. Under those conditions, Qwen4 performed well.
- The test repository and hidden tests were created for this pilot, and each task ran once. Large real repositories (where files must be found), root-cause investigation, and work touching 5+ files were not tested. That work remains F (stronger model).
- The relay main turn ran on `gpt-6.1-terra`; design, verification, and review were done by the verifier script and this Opus session. In real use, the main conversation model plays that role.
- The 12 pilot tasks ran on the old code before the gateway restart. After the restart, one more T01 run confirmed `로컬(L 등급)`, hidden-test pass, and a `kind=local_done` record. An L delegation without a test command was confirmed to be assigned to a cloud model with `로컬 불가(테스트 명령 없음)`.

## Reproduce

```text
cd source/pilot
/usr/bin/python3 run_pilot.py all        # Results: ~/.hermes/cache/scratch/jev-pilot-results.jsonl; workspace: ~/.hermes/cache/scratch/jev-pilot/
```
Task cards and hidden tests: `source/pilot/tasks.py`; starting repository: `source/pilot/seed/`.
