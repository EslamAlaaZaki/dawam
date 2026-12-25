# Changelog

## 1.9.1 — 2026-12-25

- **Web access: more search services.** Admins can add Brave, Exa, Perplexity, Parallel, Serper or any custom JSON search service, test it before saving, and set the order in which they are tried. If one fails, the next one is used.
- **Web access: page readers.** A new Page reading tab shows what reads web pages for the Assistant: the built-in reader, Crawl4AI, Jina Reader, and now Firecrawl, Tavily, Exa, Parallel or a custom service. Add, test and order them the same way as search.
- Workspaces that are internal-only have their own order for search and for page reading, and only ever use services inside your network.
- The Assistant can read long web pages part by part instead of stopping at the first one, reads up to 10 pages per answer, and keeps table cells apart.
- PDF links can now be read when a reader that supports PDFs, such as Jina Reader, is in the order.
- `DAWAM_JINA_API_KEY`, `DAWAM_CRAWL4AI_URL` and `DAWAM_CRAWL4AI_API_TOKEN` still work, as defaults that an admin can change on the page.
- Language models: the Fallback models tab uses the same ordered lists, and long model names wrap.
- Core and Mart columns that come from accepted PII now show the PII icon in Tables, in Mappings and in the table details opened from the diagram.
- Generating the Staging Layer now scores it right away and creates its DDL files. Before, Staging checks kept saying "Staging has no tables yet".
- The AI runs page loads older runs and jobs as you scroll, and its counts and totals cover all matching results instead of the newest 100.
- Invitation, password reset and SMTP test emails now share a design with a plain-text version.

## 1.9.0 — 2026-12-20

- The README now shows the same animated app preview as the website, playing automatically at the top of the page.
- Two demo videos are out: a 7-minute overview and a 32-minute full demo. The website plays both, and the README links to them.

## 1.8.4 — 2026-12-18

- The Assistant's prompt-injection check is now off by default, so its warning no longer appears in the chat. Set `DAWAM_INJECTION_CHECK_ENABLED=true` to turn it back on.
- Auto-link now shows its suggestions as soon as the job finishes, without reloading the page.
- Mapping drafts handle Mart tables with totals better: valid `GROUP BY` mappings are no longer skipped when only one side names the table.
- Mapping drafts now propose a branch from each source system for a shared table (for example a customer table fed by both Core Banking and CRM), not just from the first one.
- Arabic and English name detection keeps working: the server stays on a PyTorch version that can load its name model.

## 1.8.3 — 2026-12-17

- Deleting a Workspace no longer fails with an error when its Data Warehouse design has foreign keys or its KPIs are linked to a Source System.

## 1.8.2 — 2026-12-17

- The Assistant no longer flags business phrases like "ignore the prompt" when a report is describing how it handles filters.

## 1.8.1 — 2026-12-17
- Generating a DW layer no longer drops a whole table when one of its indexes names a column the table doesn't have. Only that index is skipped, with the table's real column names in the reason, and the next fix round can correct it.
- An index can name a foreign key loosely (for example by its role and target), as long as only one column could match. A name that could match more than one column is skipped, never guessed.
- When generation skips an action, the reason names the field to fix and the values it takes. The fix round shows an example of the same kind, and DAWAM points out unknown or misplaced keys.
- Core and Mart generation keep suggestions with missing grain, fact type, descriptions, measure additivity or naming issues. The Suggested row shows why it needs review. For a fact without a type, DAWAM uses periodic snapshot for a Mart aggregate and transactional otherwise.
- DW generation now asks the AI up front for a description on every new table and column, and a grain and fact type on every fact, so fewer suggestions arrive with warnings.

## 1.8.0 — 2026-12-16
- A Workspace can now run without an agent model. Choose "None: AI features are off" when you create it, or uncheck every agent model in Settings → AI.
- With no agent model, AI is off in that Workspace. The header shows a "No registered model" chip, and the Assistant and every button that starts AI work are disabled, with the reason on hover. Suggestions the AI already made can still be accepted or rejected, and past Assistant chats stay readable.
- Detect PII and Find relationships still work with AI off, using the rules only.
- Turning AI off asks first when AI jobs are queued or running, then cancels them. Snapshots, profiling, indexing and DDL keep running.
- Admins removing a model can choose "None: turn AI off in these Workspaces" instead of a replacement.
- Settings → AI: agent and light models are now chosen in one dropdown each, where you also set the default.

## 1.7.2 — 2026-12-15
- **License:** from this release DAWAM is licensed under the GNU AGPLv3 (`AGPL-3.0-only`). Releases up to 1.7.1 stay under Apache 2.0. Contributions are accepted under a Contributor License Agreement (`CLA.md`), and the app links to its source code.
- A new look across the app: a deep teal accent and the Dal (د) logo.
- The Workspaces home shows each Workspace as a card, with its actions in a "⋯" menu.
- The admin pages share one layout and filter bar. In the sidebar, the AI, Email and Security pages sit in their own groups, renamed **Sign-up**, **Email server** and **AI runs**.
- Workspace management: Settings is one tabbed page that also holds Members. **Document index** and **Audit** open from the Workspace menu. Leave, Archive and Delete are icon buttons, and the Workspace switcher is redesigned.
- The overview pages (Workspace, Systems, a Source System, Data Warehouse, Staging, Core and Mart) share one layout: number cards, the main table, and **Needs attention**, which includes AI review findings.
- Connection settings moved from the tree to the Source System page: **Set up connection** opens a side sheet with **Live connection** and **Import from template**.
- Documents tables show a file-type icon, the name with its extension greyed out, and a download button on hover.
- Every dropdown uses the same styled select.
- Core and Mart tables have a **Keys and relationships** tab, as Source tables do, listing keys, relationships in both directions (with links to the related tables) and indexes.
- The architecture diagrams and the database ERD use the DAWAM look, and their light and dark modes follow your system.
- The docs, the sample scenarios and the website now match the app, including the Checks and AI review pages and Suggested tabs.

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
