<!-- Paste into each audit's README (gho-integrity-audit, dhs-api-audit, wdi-integrity-audit, drug-label-dosing-audit). Replace AGENCY_ID with GHO, DHS, WDI or DM. -->

## Fix tracker

[![Fix tracker: are the reported errors fixed?](https://img.shields.io/badge/fix%20tracker-weekly%20live%20check-1c5cab)](https://frostbyrne.github.io/agency-fix-tracker/)

The errors confirmed here were reported to the publishing agency. The [Agency Accountability Tracker](https://frostbyrne.github.io/agency-fix-tracker/) re-queries the agency's live API every week and tests mechanically whether each reported error is still present: still wrong, partially fixed, fixed, or regressed. It records the date a fix was first seen and keeps an append-only history. Probes are samples of each issue, so a fixed probe does not mean every affected record is fixed. Issue IDs on the tracker are `AGENCY_ID-RCnn` for this audit's root causes. Source: [Frostbyrne/agency-fix-tracker](https://github.com/Frostbyrne/agency-fix-tracker).
