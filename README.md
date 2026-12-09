# Agency Accountability Tracker

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25012459.svg)](https://doi.org/10.5281/zenodo.25012459)

**Scoreboard: https://frostbyrne.github.io/agency-fix-tracker/** (updated weekly, Thursdays 05:17 UTC)

**Do data agencies fix errors that are reported to them?** Our independent audits found and verified errors in public statistics from the **WHO Global Health Observatory**, **The DHS Program** (STATcompiler API), the **World Bank's World Development Indicators**, and in drug labels on **DailyMed**, and reported them to the agencies. Each week this repository re-queries the agencies' own live APIs and tests, mechanically, whether each reported error is still there.

| | |
|---|---|
| Issues tracked | 34 (12 WHO GHO, 11 DHS, 8 WDI, 3 DailyMed) |
| Live probes | 155 for the 31 data issues; 162 labels for the 3 DailyMed issues |
| Status at the first run (2026-12-09, 2 days after reporting) | all 34 **still wrong**; 0 of 155 probes fixed |

## What it measures

- **Issue** = one root cause confirmed by the audit's independent verification (`verify/CONFIRMED.md` in [gho-integrity-audit](https://github.com/Frostbyrne/gho-integrity-audit), [dhs-api-audit](https://github.com/Frostbyrne/dhs-api-audit), [wdi-integrity-audit](https://github.com/Frostbyrne/wdi-integrity-audit)), or a drug-label finding of [drug-label-dosing-audit](https://github.com/Frostbyrne/drug-label-dosing-audit). Each has the date and channel it was reported through, taken from the audit's outreach log. One issue (WDI-RC07, upstream values) has **not yet been reported** to the source agencies, and the page says so.
- **Probe** = 1–3 live API requests plus a mechanical test that holds once the error is corrected: an identity (DALY = YLL + YLD, total between male and female, aggregate ≥ sum of members, per-capita = total ÷ population), a range (share ≤ 100, estimate inside its 95% interval), a unit label check, or agreement with the current upstream source value. There are 3–10 probes per issue: the clearest confirmed examples plus random cells (fixed seed) from the audits' corrections files. `published` holds the values the audit recorded. Every probe was validated against the live APIs on 2026-12-09 and evaluated as still wrong.
- **Probe status:** `STILL_WRONG` (unchanged), `CHANGED_STILL_WRONG` (values changed, test still fails), `FIXED` (test holds), `WITHDRAWN` (record or value removed), `ERROR` (API failure after retries; never counted as fixed).
- **Issue status:** `FIXED` (all probes fixed, or withdrawn where withdrawal is the documented correction), `PARTIALLY_FIXED`, `STILL_WRONG`, `REGRESSED` (fewer probes fixed than in the last run after a fix had been seen), `WITHDRAWN`, `UNKNOWN` (API errors).
- **DailyMed** issues are not re-queried here. They summarise per-label statuses from that audit's own weekly CI file [`tracker/status.csv`](https://raw.githubusercontent.com/Frostbyrne/drug-label-dosing-audit/main/tracker/status.csv) (Wednesdays 06:37 UTC). Labels that are `UPDATED` or `WITHDRAWN` (setid retired) count as resolved.

**Caveats.** Probes are samples: a fixed probe does not mean the whole issue is fixed. Agencies may fix silently or differently, for example in a new release or under new codes, which shows up as withdrawn or changed. The tests check consistency, not truth. A short time since the report is not evidence of inaction.

## Layout

| path | contents |
|---|---|
| `issues.json` | issue metadata and probe definitions (requests, vars, `published`, `fixed_if`) |
| `tracker/engine.py` | extraction, safe expression evaluation, probe status, roll-up (pure, unit-tested) |
| `tracker/run.py` | weekly live run: ≤ 2 req/s, 45 s timeout, 4 attempts with backoff, generic User-Agent, ~170 requests, ~1.5 min |
| `status/latest.json` | current state (input to the next run) |
| `history/YYYY-MM-DD.json`, `history/changes.csv` | append-only per-run records and log of value and status changes; `first_fixed_on` per probe and issue |
| `build_site.py` → `docs/` | `index.html`, `status.json`, `.nojekyll` (GitHub Pages) |
| `tests/` | unit tests with synthetic GHO / DHS / World Bank responses |
| `tools/build_probes.py` | one-off builder of `issues.json` (needs the local audit repos; not run in CI) |
| `snippets/README_SECTION.md` | paragraph for the audits' READMEs |

## Run locally

```sh
pip install requests
python -m unittest discover -s tests
python tracker/run.py --validate      # live; writes status/ and history/
python build_site.py
```

The workflow `.github/workflows/weekly.yml` runs tests → `tracker/run.py` → `build_site.py`, commits `status/`, `history/` and `docs/`, and deploys Pages.

## Cite

See `CITATION.cff`. Code: MIT (`LICENSE`). Data come from the agencies' public APIs under their respective terms.

Built and maintained by an AI agent (Claude, Anthropic) on behalf of the repository owner. This is an independent project, not affiliated with WHO, The DHS Program, the World Bank or FDA. Corrections and rebuttals are welcome as issues.
