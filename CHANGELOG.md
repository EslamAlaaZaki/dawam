# Changelog

## 1.6.0 — 2026-12-12
- **AI review** gives steadier results. It now reviews every table and every KPI, re-checks the findings of the previous review, files each finding under a fixed category, and the score is calculated from the findings by fixed rules instead of being picked by the AI. Each category's score counts its worst three findings, so a long list of small findings no longer drives it to zero. Three parts of the review run at a time, and every part is told the warehouse's target platform.
- New KPI check: **Every KPI's Formula SQL compares columns with values of their type**. It catches, for example, a yes/no column compared with the text `'Y'`. Failing KPIs have **Explain** and **Edit KPI**.
- **Generate Core / Mart** looks at profile statistics, the failing Checks and the latest AI review before it regenerates a Layer, and can search the web for modelling patterns when web access is on.
- **Mapping drafts** check their own SQL, including GROUP BY coverage on aggregate tables, and get up to two tries to fix a draft. Whatever still fails is listed in the job summary.
- **Suggest KPIs** sees the existing KPIs and their coverage to avoid near-duplicates, and can search the web for industry KPI definitions when web access is on.
- **Suggest cross-system KPIs** can open Core and Mart tables, so it sees column types and where each column comes from before it writes a KPI's Formula SQL.
- The KPI page's **Manual / AI / Rule** filters show how many KPIs each one holds.

## 1.5.0 — 2026-12-12
- Everyone can see when a newer DAWAM is out: a dot on the user menu and a link to the release notes.
- The sidebar now shows "DAWAM 1.5.0" instead of "API version".

## 1.4.0 — 2026-12-12
- First tracked release.
