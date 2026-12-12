# Bank sample: Core Banking and CRM

A ready-to-run demo for the whole DAWAM flow. **Najd National Bank** is a made-up Saudi retail bank with two source systems that share customers: **Core Banking** on PostgreSQL (customers, accounts, transactions, branches) and **CRM** on MySQL (contacts carrying the Core Banking customer number, relationship managers, campaigns and their responses, complaints). Both databases come seeded with a year of deterministic data (2025, as of 31 December 2025), a few undeclared relationships, Saudi personal data to detect, and documents to upload. Because the two systems share customers, the warehouse calls for a conformed customer dimension fed by one Mapping Branch per system.

All names, IDs, phone numbers, emails and IBANs are generated. They pass the format and checksum checks DAWAM's PII scan uses, but belong to nobody.

| Path | What it is |
| --- | --- |
| `compose.yaml` | The two databases, as the standalone Compose project `dawam-sample-bank` |
| `databases/corebank/init.sql` | Core Banking: schema, data, a view, a function and the read-only user |
| `databases/crm/init.sql` | CRM: schema, data, a view, a procedure and the read-only user |
| `docs/` | Documents to upload: two System Architecture Documents (DOCX), a data dictionary (XLSX), an operations runbook (PDF) and a glossary (Markdown). Each built file has its Markdown source next to it |
| `kpis.md` | Nine KPIs to enter by hand |

## Run, stop, reset

From the repository root, with Docker running:

```sh
docker compose -f samples/bank/compose.yaml up -d --wait   # start; the first start seeds the data
docker compose -f samples/bank/compose.yaml down           # stop, keep the data
docker compose -f samples/bank/compose.yaml down -v        # stop and delete the data (the next start seeds it again)
```

No `.env` is needed. The databases publish ports **5433** and **3307** on the host; free them first if something else uses them. They have nothing to do with DAWAM's own Compose project, so start DAWAM as usual (see the root `README.md`).

## Connection details

| | Core Banking | CRM |
| --- | --- | --- |
| Engine | PostgreSQL | MySQL |
| Host | `host.docker.internal` | `host.docker.internal` |
| Port | 5433 | 3307 |
| Database | `corebank` | `crm` |
| Username | `dawam_reader` | `dawam_reader` |
| Password | `dawam_reader` | `dawam_reader` |
| Allowed Database Schemas | `banking` | `crm` |

As SQLAlchemy URLs:

```text
postgresql+psycopg://dawam_reader:dawam_reader@host.docker.internal:5433/corebank
mysql+pymysql://dawam_reader:dawam_reader@host.docker.internal:3307/crm
```

DAWAM runs in Docker, so `localhost` would point at DAWAM's own container. `host.docker.internal` reaches the host on Docker Desktop (Windows and macOS). On Linux, use the host's IP address or the Docker bridge address, usually `172.17.0.1`.

`dawam_reader` can only read: on PostgreSQL it has `SELECT` on the `banking` tables and its sessions are read-only (function definitions are readable by default); on MySQL it has `SELECT` and `SHOW VIEW` on `crm`, plus `SHOW_ROUTINE` so DAWAM can read the procedure's body. The connection test therefore shows no write warning. The admin users (`corebank_admin` / `corebank_admin`, `root` / `crm_admin`) are for poking at the data yourself, never for DAWAM. The passwords are sample values: don't expose these ports on a shared network.

## A model

The AI steps (descriptions, KPI suggestions, Core and Mart generation, mappings, evaluation, document questions) need a model. Configure any real model with an API key, or a local one, under **AI > Language models** in the admin sidebar before creating the Workspace; see [`docs/install.md`](../../docs/install.md).

## Demo script

Each step says where it happens: in the **UI**, or by asking the **Assistant** (the **Assistant** button at the top of every Workspace page). Long-running work shows up under **Background jobs** in the header. DW generation, relationships, KPI, PII and data catalog suggestions are accepted or rejected one by one in their **Suggested** tabs; mapping suggestions work the same way in each Layer's **Mappings > Suggested** tab.

1. **Workspace (UI).** On **Workspaces**, create a Workspace named "Najd National Bank" with business domain "Retail banking", and pick the models. *Point out:* the Workspace holds the source systems, the warehouse and everyone's work; the stepper at the top tracks Source Analysis, KPIs and DW Modeling.

2. **What the AI may see (UI).** A new Workspace lets the AI see metadata only. For the document questions and profile-aware suggestions below, open **Workspace settings > AI privacy**, turn on **Documents** and **Profile statistics** (each asks you to confirm), and press **Save**. Only an owner can change them.

   *Point out:* metadata is always shared, and profile statistics, documents and sample rows are three separate opt-ins that apply to every model role, so data exposure is a deliberate choice.

3. **Source Systems (UI).** Open **Systems** and use **Add Source System** twice: "Core Banking" with System Code `cbs`, and "CRM" with System Code `crm`. *Point out:* the System Code is what generated names use (`stg_cbs_banking_accounts`).

4. **Connections and test (UI).** In each system's **Connection** folder, choose the **Live connection** card, enter the details above, press **Test connection**, then **Save connection**. *Point out:* the result box shows the server version and no write warning: DAWAM only reads, through a read-only user. Other schemas on the server appear as "+" chips you could add to the allowed list. (A system DAWAM can't reach uses **Import from template** instead: run the helper queries, fill in the template, then upload it.)

5. **Extraction (UI).** In **Source schema**, press **Extract metadata**. *Point out:* the Snapshot captures tables, columns, keys, indexes, views and routines (`v_customer_portfolio` and `fn_branch_deposits`; `v_open_complaints` and `sp_campaign_results`), the latest snapshot's counts now show under the heading, and the system's folder shows its Source summary.

6. **Browse and ER diagram (UI).** Open a table in the **Source schema** tree (Database Schema > Tables, Views, and Programmability > Functions, Procedures), or use the **Search by name** box, then open **ER diagram** and tick a few tables in the **Tables** list. *Point out:* the Relationships list under the diagram and its count narrow to the same filter, and only the declared foreign keys are drawn so far: `accounts` to `customers` and `account_types`, `transactions` to `accounts`, `campaign_responses` to `campaigns` and `complaints` to `contacts`.

7. **Profiling (UI).** In **Source schema**, press **Profile all tables** in the header (or open `customers`, `accounts` and `transactions` and press the re-profile button next to \"Not profiled yet\"). Then, in a table's **Profile** tab, an owner turns on **Keep top values**, which starts profiling to collect them. *Point out:* null % (`email`, `closed_on`, `merchant_category`), min/max dates and amounts, and the skew in `segment` and `status`; the bars show null shares and the **Unique** and **Constant** tags mark such columns; personal-data columns show a red shield and "Hidden" instead of top values or min/max.

   *Across the system:* open the system's **Profiling** folder. The cards show how much is profiled, what is out of date (profiled before the latest Snapshot), the findings and the growth. **Tables** lists each table's status, its sampled rows (**Capped** when the sample hit its limit) and its findings count; tick tables and press **Profile selected**, or use **Profile all tables** and **Profile out-of-date tables** in the header. **Findings** lists every all-null, mostly-null, constant and unique-but-not-a-key column across the system, and **Open profile** and **Open column** jump to that table's **Profile** tab. *Point out:* protected columns get only the null findings, so no value of theirs is shown. **Data growth** needs two Snapshots: press **Extract metadata** again later for a second one. The sample's data doesn't change, so expect little or no growth.

8. **Relationships (UI, or Assistant).** In each system's **Source schema** folder, press **Find relationships** and wait for the background job to finish. It opens the **Relationships** tab on **Suggested** (the tab's badge says how many are to review). Press **Accept** or **Reject** on each row, or per table in its **Keys and relationships** tab; or ask the Assistant: "Find relationships for Core Banking". It starts the same job and links to the **Suggested** tab; accept or reject each row there as above (the Assistant never decides a relationship itself). *Point out:* three undeclared relationships per system, each with its evidence: what found it (**rules**, **AI** or **both**: the rules match names and types and read the JOINs in the views and routines, the AI reads the tables' metadata, never their data), and the counts the job ran on the source database (how many rows match, the orphan rows and the distinct values; counts only, each query cancelled after 45 s). The confidence comes from those counts, so these pairs score high: `accounts.branch_id`, `customers.home_branch_id` and `transactions.txn_type_code` in Core Banking; `contacts.rm_id`, `campaign_responses.contact_id` and `complaints.category_code` in CRM. `customers.home_branch_id` is found only because the view joins it. Accepted relationships move to the **Current** list and appear on the **ER diagram** as dashed lines, listed as "Inferred, accepted"; the ER diagram's header links back to the review. Every list shows a relationship as `[FK] table.column → [PK] table.column` with its cardinality. Without an agent model the job still runs on the rules alone (its log says why), and a pair the AI suggests that no rule finds shows as **AI**.

   *Fix by hand:* in Core Banking, **Reject** `customers.home_branch_id`, then open the **Rejected** tab and press **Accept** to bring it back. Or delete an accepted one from **Current** (it moves to **Rejected** and is never suggested again), then press **Add relationship**, search for the table and column on each side, and add it back: it shows as **Manually added**, has no confidence, and later **Find relationships** runs leave it alone. Declared foreign keys show a lock and can't be deleted.

9. **PII review (UI).** Name rules flagged the obvious columns at extraction. In each system's **PII** folder, press **Detect PII** (every table is ticked; untick any to narrow it) and **Start detection**. That starts the value scan and the AI review together (only the AI review when the system has no Connection). When the jobs finish, the **Suggested** tab lists one row per column; **Matched rules** shows each rule under its source (Name, Values, AI or Manual) with its own confidence, most confident first: pick the category and **Accept**, or **Reject**, and watch the column move to the **PII** and **Accepted** tabs or to **Rejected**. On the **PII** tab, **Add PII column** flags a column by hand, and the delete icon removes PII (blocked while staging hashes the column).

   *Point out:* national IDs, IBANs, `+966` and `05` mobile numbers, emails and dates of birth are found with their category and the share of sampled rows that matched, names are flagged by column name, and CRM's vaguely named `contacts.id_number` is caught by its values alone. Sampled values are never stored, and the ER diagram marks tables with protected columns.

10. **Data catalog (UI or Assistant).** In Core Banking's **Source schema**, press **Suggest catalog entries**, or ask the Assistant "Suggest catalog entries for Core Banking". When the job finishes, open the **Data catalog** tab and accept the suggestions, then do the same for CRM. *Point out:* `customers`, `accounts` and `contacts` are master data, `transactions`, `campaign_responses` and `complaints` transactional, and the code tables reference data. Nothing changes until you accept, and a second run only fills gaps.

11. **Documents (UI and Assistant).** In each system's **Documents** folder, use **Upload a document**: `SAD-CoreBanking.docx`, `data-dictionary.xlsx`, `operations-runbook.pdf` and `glossary.md` under Core Banking, `SAD-CRM.docx` under CRM. The **Status** column moves to **Indexed** (with the caption "Text extracted") once the background job has read each file. Then ask the Assistant: "What counts as a dormant account?", "When does the dormancy job run?" and "What is the SLA for ATM complaints?". *Point out:* the answers come from the documents (12 months without a customer-initiated transaction, 24 for Youth Savings; DORM-01 at 02:30; 2 days).

12. **KPIs (UI and Assistant).** Enter the KPIs in [`kpis.md`](kpis.md): **+ Add KPI** in each system's **KPIs** folder, and **+ Add cross-system KPI** in **Data Warehouse > KPIs**. Then press **Suggest KPIs** on the CRM **KPIs** page (or ask the Assistant: "Suggest KPIs for CRM"), and **Suggest cross-system KPIs** on **Data Warehouse > KPIs**. *Point out:* suggestions wait in the **Suggested** tab with the AI's rationale (open one to see the tables it is **based on**); accept or reject each one. Deleting an accepted suggestion moves it to **Rejected**. Only the **KPIs** tab (added by hand plus accepted) feeds the warehouse design. **Data Warehouse > KPIs** lists every KPI with where it is documented. Until the warehouse exists a KPI has only its formula in words.

13. **Set up Data Warehouse (UI).** Open **Data Warehouse** and fill in the setup dialog: a **Target platform**, **Date dimension: first year** 2024 and **last year** 2026, the weekend days, and optionally **Include Hijri calendar attributes**. Press **Set up Data Warehouse**. *Point out:* the KPIs, Staging, Core, Mart, AI review, Lineage, Documents and DDL folders appear (KPIs is a folder under Data Warehouse, first, with its own **Checks** page).

14. **Staging (UI).** Open **Data Warehouse > Staging > Mappings** and press **Generate Staging Layer** (Staging has no Model page: its tables and columns are listed and edited on Mappings). *Point out:* one Staging Table per source table (`stg_cbs_banking_customers`, `stg_crm_crm_contacts`, ...) with translated types and audit columns, generated by software, not AI. Naming issues and review flags show on the same page, and Staging has its own **Checks** page.

15. **Core and Mart generation (UI, or Assistant).** In **Core > Model**, press **Generate Core layer** and wait for the background job (a status bar shows it running; the bell says "Core layer: N suggestions" when it ends). Open the **Suggested** tab: one row per change (Add a table with its columns, the date dimension, a column or an index; Change; Rename; Rename + Change; or Remove, which lists **Also removes**). A ⚠ marks a row that overwrites your hand edit. The model sends only what changes, so a rerun that has nothing to add says "No changes suggested". Anything it could not keep is listed in the collapsed **Skipped** section below, with the reason (the AI already had up to 3 rounds to fix it); **Dismiss** hides it. A waiting row whose target changed since reads **Out of date**: reject it. On PostgreSQL, SQL Server and Oracle the suggestions include indexes, named by DAWAM. Accept the dimensions first: a fact that needs a suggested dimension says "Accept core.dim_x first" until you do. Then, in **Mart > Model**, press **Generate Mart layer** (it waits until Core has an accepted fact) and accept its suggestions the same way. Or ask the Assistant: "Generate the Core layer"; it starts the same job and links to **Core > Model > Suggested** (asked for both layers, it starts Core only and tells you to accept Core first, then ask for Mart). Nothing changes until you accept. The run follows DAWAM's rules: Core models every staging table (from both systems); every Mart table is an aggregate or snapshot of Core facts that points at Core's dimensions (`core.dim_customer`), never a copy; every new name follows the naming rules (`fact_`, `dim_`, lower case); every foreign key takes its key's type (`bigint`, the date key `integer`); and every table and column gets a business description. Then explore **Core > Model**: **Tables** lists the tables; open one to see its columns (the ⓘ on **Role** and **Details** explains each badge; a Core fact's foreign key shows its lookup, which opens **Core > Mappings**), edit a column with its pencil, and its **Indexes** (add, reorder or delete one). **Diagram** draws the star: drag tables around, click one for its details (columns with descriptions, indexes, relationships), and read the **Relationships** table under it. *Point out:* look for a conformed customer dimension fed by both systems, facts for transactions, campaign responses and complaints, and the date dimension. Then open **Data Warehouse > KPIs**: rule suggestions built from the new facts appear in **Suggested** with formula SQL and **Feasibility**.

16. **Link the KPIs (UI, or Assistant).** Open **Data Warehouse > KPIs**. Link each KPI to the measures it is computed from: open one (for example Total deposits) and press **Edit links** in its side panel (or in the Edit KPI form), tick the Core or Mart columns, and **Save**; or press **Auto-link** in its row, or **Auto-link KPIs** in the header for every KPI without links (or ask the Assistant: "Link the KPIs"). Auto-link is a background job: when it ends, the **Link suggestions** tab lists one row per KPI with the columns it suggests, or "Can't be computed from the model" with a reason: **Needs redesign** (the data is in Staging, so generate Core or Mart again) or **Not in sources** (no Source System has it). **Accept**, **Edit** or **Reject** each row, or **Accept all**; nothing changes until you accept. A KPI the model can't compute yet (for example Complaints per 1,000 customers) can instead be marked in Edit links with **The model can't compute this KPI yet** and a reason and a note of what is missing. After generating again, **Auto-link KPIs** reads again every waiting suggestion and the linked or marked KPIs, and suggests a change only where the answer differs from the current links. The run reads "N linked, N can't be computed, N skipped"; skipped KPIs, with the reason, are in the collapsed **Skipped** section of the tab, and a suggestion the model has since outgrown reads **Out of date** (Reject only). *Point out:* the **Links** column shows **Supported**, **Needs redesign**, **Not in sources** or **Not linked** for each KPI, and Auto-link stays disabled until Core or Mart has tables.

17. **Mappings (UI, or Assistant).** In **Core > Mappings**, press **Draft Core mappings** and wait for the background job (a strip shows it running; the bell says "Core mappings: N suggestions" when it ends). Open the **Suggested** tab: one row per change, grouped by table: a **new branch** with all its column mappings, a **new mapping** for a column a branch left unmapped, a **Table rule** (how the branches combine and the keys they match on), or a **change** (with a ⚠ when it overwrites a mapping you edited). A branch with a bad column is skipped whole and listed in the collapsed **Skipped** section with the reason; a waiting row whose table changed reads **Out of date** (Reject only). Open a row to read the branch SQL and its columns, or the value now beside the suggested one. Accept each table's branches before its Table rule: the rule says "Accept branch X first" until you do. Rejecting a branch also rejects the rows that need it, after a confirmation. Then, in **Mart > Mappings**, press **Draft Mart mappings** (it does not wait for Core's mappings) and accept its suggestions the same way: every Mart table reads Core only, never staging. Or ask the Assistant: "Draft the Core mappings"; it starts the same job and links to **Core > Mappings > Suggested** (it says the run is already going if one is). Nothing changes until you accept. To draft one table again, open it in **Mappings** and choose **Redraft mappings** from its ⋯ menu; a new run replaces the suggestions still waiting (a table run only that table's). Edit a mapping by hand and it shows an **edited** badge: a later run shows its change to that mapping with a ⚠. *Point out:* `dim_customer` gets one branch per system (Core Banking and CRM) and a Table rule that matches them on the customer number (`contacts.core_customer_no` = `customers.customer_no`); a fact's foreign keys get lookups into their dimensions.

18. **Checks and AI review (UI and Assistant).** Open **Data Warehouse > Core > Checks**: the Checks score and grade and the trend. Press **Run checks** to score again. Each failed check lists its objects with **Explain**, and a fix button (**Edit in Model**, **Edit in Mappings**, ...) where there is one. Then open **Data Warehouse > KPIs > Checks**: the KPIs score, the **Coverage** (how many KPIs the model supports, by Source System) and four rule-based checks (every KPI has a description, links to a measure, can be computed from the model and compares columns with values of their type in its Formula SQL), whose failures offer **Explain**, **Edit links**, **Auto-link** or **Edit KPI**. The Data Warehouse's Checks score is the average of four areas: KPIs, Staging, Core and Mart. Then open **Data Warehouse > AI review** and press **Run AI review** (owners and editors), or ask the Assistant: "Review the Data Warehouse". A background job reviews every table and every KPI in batches, then each area, re-checks the previous review's findings and lists findings, high severity first, each under a fixed category. The score of KPIs, Staging, Core and Mart is computed from the findings by rules, each with a reason. Filter them by **Area** and **Category**, press **Explain** on one to ask the Assistant about it, and open an earlier review from **History**. *Point out:* the rule-based Checks score, computed by software, and the AI review are separate: the AI review is advice only, never changes the Checks score, and two runs on the same model land close to each other.

19. **Lineage (UI).** Open **Data Warehouse > Lineage**, pick a KPI (for example Total deposits) or a column, click a card for its details, and right-click a column to switch to its lineage (a source column's shows everything that depends on it). *Point out:* every DW column traces back to its source column, and PII follows the lineage.

20. **Exports (UI and browser).** The data dictionary is **Data dictionary ▾ > Download (XLSX)** in each **Source schema**. The DDL, the documentation pack and the mapping sheet are downloads: open these addresses in the browser while signed in, with the Workspace's id from the address bar in place of `<workspace>`:

    ```text
    /api/v1/workspaces/<workspace>/data-warehouse/ddl?layer=core
    /api/v1/workspaces/<workspace>/documentation-pack?format=html
    /api/v1/workspaces/<workspace>/data-warehouse/mapping-sheet?format=xlsx
    ```

    The Assistant can also save the DDL or the mapping sheet into **Files** ("Save the Core DDL to the files"). *Point out:* every export is built from the same design, so they always agree; on PostgreSQL, SQL Server and Oracle the DDL also creates the indexes.

## Rebuilding the documents

The DOCX, XLSX and PDF files in `docs/` are built from the Markdown file of the same name, whose first line says the format (`<!-- build: docx -->`). After editing a source, rebuild from the repository root with [uv](https://docs.astral.sh/uv/) and commit both files:

```sh
uv run samples/build_docs.py samples/bank
```

The script declares its own dependencies (python-docx, openpyxl, fpdf2), so it needs nothing from DAWAM's environment. The output is deterministic: rebuilding unchanged sources gives identical files. `glossary.md` ships as Markdown and is not built.
