# Changelog

## 1.7.1 — 2026-12-13
- Every notification now opens the page it is about. A finished or failed job opens where its result is shown: KPI suggestions, KPI link suggestions, AI review, a system's Profiling, PII, ER diagram or Source schema, the DDL, or the Document index.
- A job waiting for your answer, and a finished Assistant task, open the Assistant on that job, where you can answer it, follow its progress or cancel it.
- A mention opens the table, column, KPI or mapping the comment is on.
- A request for a live Connection opens the system's Connection page.

## 1.7.0 — 2026-12-12
- **AI review** findings can be dismissed, with an optional reason, and restored. Dismissed findings sit in their own tab, don't count in the score, stay dismissed in later reviews, and the next review is told not to raise them again.
- **AI review** keeps a finding from the previous review open only when it can quote what it sees now; otherwise the finding is dropped. The score is gentler on each finding, so the same findings now give a fairer score.
- **Draft mappings** has a menu to draft only the tables that still have unmapped columns.
- Accepting a **Generate Core / Mart** suggestion that renames a table, or renames, retypes or changes whether a column may be empty, first shows what it also changes downstream, the same popup a manual edit shows.
- **Generate Core / Mart** no longer loses changes the AI sends without their details: it is told exactly what each change needs and shown an example when one is incomplete.
- The Data Warehouse overview has a **Download** menu: the score report, a new AI review report (with the dismissed findings), the PII inventory and the documentation pack. Reports download as PDF, Markdown or Excel.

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
