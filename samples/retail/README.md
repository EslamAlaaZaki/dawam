# Retail sample: POS and E-commerce

A ready-to-run demo for the whole DAWAM flow. **Rimal Retail** is a made-up Saudi retail chain that sells in stores and online, with two source systems that share customers and products: **POS** on PostgreSQL (stores, products, loyalty customers, till receipts and their lines) and **E-commerce** on MySQL (online customers carrying their POS loyalty number, orders and items by SKU, payments, carriers and shipments). Both databases come seeded with a year of deterministic data (2025, as of 31 December 2025), a few undeclared relationships, Saudi personal data to detect, and documents to upload. Because the two systems share customers (by loyalty number or email) and products (by SKU), the warehouse calls for a conformed customer dimension and a conformed product dimension, each fed by one Mapping Branch per system.

All names, phone numbers and emails are generated. They pass the format checks DAWAM's PII scan uses, but belong to nobody.

| Path | What it is |
| --- | --- |
| `compose.yaml` | The two databases, as the standalone Compose project `dawam-sample-retail` |
| `databases/pos/init.sql` | POS: schema, data, a view, a function and the read-only user |
| `databases/shop/init.sql` | E-commerce: schema, data, a view, a procedure and the read-only user |
| `docs/` | Documents to upload: two System Architecture Documents (DOCX), a data dictionary (XLSX) and a glossary (Markdown). Each built file has its Markdown source next to it |
| `kpis.md` | Ten KPIs to enter by hand |

## Run, stop, reset

From the repository root, with Docker running:

```sh
docker compose -f samples/retail/compose.yaml up -d --wait   # start; the first start seeds the data
docker compose -f samples/retail/compose.yaml down           # stop, keep the data
docker compose -f samples/retail/compose.yaml down -v        # stop and delete the data (the next start seeds it again)
```

No `.env` is needed. The databases publish ports **5434** and **3308** on the host; free them first if something else uses them. They have nothing to do with DAWAM's own Compose project, so start DAWAM as usual (see the root `README.md`). The names and ports differ from the bank sample's, so both scenarios can run at the same time.

## Connection details

| | POS | E-commerce |
| --- | --- | --- |
| Engine | PostgreSQL | MySQL |
| Host | `host.docker.internal` | `host.docker.internal` |
| Port | 5434 | 3308 |
| Database | `pos` | `shop` |
| Username | `dawam_reader` | `dawam_reader` |
| Password | `dawam_reader` | `dawam_reader` |
| Allowed schemas | `retail` | `shop` |

As SQLAlchemy URLs:

```text
postgresql+psycopg://dawam_reader:dawam_reader@host.docker.internal:5434/pos
mysql+pymysql://dawam_reader:dawam_reader@host.docker.internal:3308/shop
```

DAWAM runs in Docker, so `localhost` would point at DAWAM's own container. `host.docker.internal` reaches the host on Docker Desktop (Windows and macOS). On Linux, use the host's IP address or the Docker bridge address, usually `172.17.0.1`.

`dawam_reader` can only read: on PostgreSQL it has `SELECT` on the `retail` tables and its sessions are read-only (function definitions are readable by default); on MySQL it has `SELECT` and `SHOW VIEW` on `shop`, plus `SHOW_ROUTINE` so DAWAM can read the procedure's body. The connection test therefore shows no write warning. The admin users (`pos_admin` / `pos_admin`, `root` / `shop_admin`) are for poking at the data yourself, never for DAWAM. The passwords are sample values: don't expose these ports on a shared network.

## A model

The AI steps (descriptions, KPI suggestions, Core and Mart generation, mappings, AI review, document questions) need a model. Add and test a local or hosted model in **Admin > AI > Language models**, then enable its **Agent** role in **Admin > AI > Roles, budgets & usage**. Select it as the **Default agent model** in **New workspace**. See [`docs/install.md`](../../docs/install.md).

## Demo script

Each step says where it happens: in the **UI**, by asking the **Assistant** (the **Assistant** button at the top of every Workspace page), or through the **API** for the few features that have no button yet. Long-running work shows up under **Background jobs** in the header. DW generation, relationships, KPI, PII and data catalog suggestions are accepted or rejected one by one in their **Suggested** tabs; mapping suggestions work the same way in each Layer's **Mappings > Suggested** tab.

**API steps.** Sign in, open the Workspace, and paste this once into the browser's developer console. It calls the API as you, with your session and CSRF cookie. `sys` is the Source System whose folder is open: open that system's folder first, and run the `sys = ...` line again when you switch systems.

```js
const ws = location.pathname.split("/")[2];
let sys = new URLSearchParams(location.search).get("folder")?.split("/")[1];
async function api(method, path, body) {
  const csrf = document.cookie.split("; ").find((c) => c.startsWith("dawam_csrf="))?.slice(11) ?? "";
  const res = await fetch(`/api/v1/workspaces/${ws}${path}`, {
    method,
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = res.status === 204 ? null : await res.json();
  if (!res.ok) throw new Error(`${res.status}: ${JSON.stringify(data)}`);
  return data;
}
```

1. **Workspace (UI).** On **Workspaces**, create a Workspace named "Rimal Retail" with business domain "Retail", and pick the models. *Point out:* the Workspace holds the source systems, the warehouse and everyone's work; the Overview links to the Source Systems and the Data Warehouse.

2. **What the AI may see (UI).** A new Workspace lets the AI see metadata only. For the document questions and profile-aware suggestions below, open **Settings > AI privacy**, turn on **Documents** and **Profile statistics** (each asks you to confirm), and press **Save**. Only an owner can change them.

   *Point out:* metadata is always shared, and profile statistics, documents and sample rows are three separate opt-ins that apply to every model role, so data exposure is a deliberate choice.

3. **Source Systems (UI).** Open **Systems** and use **Add Source System** twice: "POS" with System Code `pos`, and "E-commerce" with System Code `ecom`. *Point out:* the System Code is what generated names use (`stg_pos_retail_products`).

4. **Connections and test (UI).** Open each Source System under **Systems**, press **Set up connection**, then choose the **Live connection** tab, enter the details above, press **Test connection**, then **Save connection**. *Point out:* the result box shows the server version and no write warning: DAWAM only reads, through a read-only user. Other schemas on the server appear as "+" chips you could add to the allowed list. (A system DAWAM can't reach uses **Import from template** instead: run the helper queries, fill in the template, then upload it.)

5. **Extraction (UI).** In **Source schema**, press **Extract metadata**. *Point out:* the Snapshot captures tables, columns, keys, indexes, views and routines (`v_loyalty_overview` and `fn_store_net_sales`; `v_orders_to_ship` and `sp_carrier_performance`), the latest snapshot's counts now show under the heading, and the system's folder shows its Source summary.

6. **Browse and ER diagram (UI).** Open a table in the **Source schema** tree (Database Schema > Tables, Views, and Programmability > Functions, Procedures), or use the **Search by name** box, then open **ER diagram** and tick a few tables in the **Tables** list. *Point out:* the Relationships list under the diagram and its count narrow to the same filter, and only the declared foreign keys are drawn so far: `products` to `categories` and `receipt_lines` to `sales_receipts` in POS, `orders` to `customers` and `order_items` to `orders` in E-commerce.

7. **Profiling (UI).** In **Source schema**, use **Profile all tables > Without top values** in the header (or open `loyalty_customers`, `sales_receipts` and `receipt_lines` and press **Profile this table**). Then, in a table's **Profile** tab, an owner turns on **Keep top values**, which starts profiling to collect them. *Point out:* null % (`email`, `customer_id` for anonymous purchases), min/max dates and amounts, negative quantities on returns, and the skew in `tier`, `receipt_type` and `payment_method`; the bars show null shares and the **Unique** and **Constant** tags mark such columns; personal-data columns show a red shield and "Hidden" instead of top values or min/max.

   *Across the system:* open the system's **Profiling** folder. The cards show how much is profiled, what is out of date (profiled before the latest Snapshot), the findings and the growth. **Tables** lists each table's status, its sampled rows (**Capped** when the sample hit its limit) and its findings count; tick tables and press **Profile selected**, or use **Profile all tables** and **Profile out-of-date tables** in the header. **Findings** lists every all-null, mostly-null, constant and unique-but-not-a-key column across the system, and **Open profile** and **Open column** jump to that table's **Profile** tab. *Point out:* protected columns get only the null findings, so no value of theirs is shown. **Growth** needs two Snapshots. The seeded source stays the same, so extracting its metadata again leaves the Snapshot count unchanged.

8. **Relationships (UI, or Assistant).** In each system's **Source schema** folder, press **Find relationships** and wait for the background job to finish. It opens the **Relationships** tab on **Suggested** (the tab's badge says how many are to review). Press **Accept** or **Reject** on each row, or per table in its **Keys and relationships** tab; or ask the Assistant: "Find relationships for POS". It starts the same job and links to the **Suggested** tab; accept or reject each row there as above (the Assistant never decides a relationship itself). *Point out:* undeclared relationships in each system, each with its evidence: what found it (**rules**, **AI** or **both**: the rules match names and types and read the JOINs in the views and routines, the AI reads the tables' metadata, never their data), and the counts the job ran on the source database (how many rows match, the orphan rows and the distinct values; counts only, each query cancelled after 45 s). The confidence comes from those counts, so these pairs score high: `sales_receipts.store_id`, `sales_receipts.customer_id`, `receipt_lines.product_id` and `loyalty_customers.home_store_id` in POS; `payments.order_id`, `shipments.order_id` and `shipments.carrier_code` in E-commerce. `loyalty_customers.home_store_id` is found only because the view joins it. Accepted relationships move to the **Current** list and appear on the **ER diagram** as dashed lines, listed as "Inferred, accepted"; the ER diagram's header links back to the review. Every list shows a relationship as `[FK] table.column → [PK] table.column` with its cardinality. Without an agent model the job still runs on the rules alone (its log says why), and a pair the AI suggests that no rule finds shows as **AI**.

   *Fix by hand:* in POS, **Reject** `loyalty_customers.home_store_id`, then open the **Rejected** tab and press **Accept** to bring it back. Or delete an accepted one from **Current** (it moves to **Rejected** and is never suggested again), then press **Add relationship**, search for the table and column on each side, and add it back: it shows as **Manually added**, has no confidence, and later **Find relationships** runs leave it alone. Declared foreign keys show a lock and can't be deleted.

9. **PII review (UI).** Name rules flagged the obvious columns at extraction. In each system's **PII** folder, press **Detect PII** (every table is ticked; untick any to narrow it) and **Start detection**. That starts the value scan and the AI review together (only the AI review when the system has no Connection). When the jobs finish, the **Suggested** tab lists one row per column; **Matched rules** shows each rule under its source (Name, Values, AI or Manual) with its own confidence, most confident first: pick the category and **Accept**, or **Reject**, and watch the column move to the **PII** and **Accepted** tabs or to **Rejected**. On the **PII** tab, **Add PII column** flags a column by hand, and the delete icon removes PII (blocked while staging hashes the column).

   *Point out:* `+966` and `05` mobile numbers, emails and dates of birth are found with their category and the share of sampled rows that matched, while names, genders (POS) and delivery addresses and postal codes (E-commerce) are flagged by their column names alone. Sampled values are never stored, and the ER diagram marks tables with protected columns.

10. **Data catalog (UI or Assistant).** In POS's **Source schema**, press **Suggest catalog entries**, or ask the Assistant "Suggest catalog entries for POS". When the job finishes, open **Data catalog > Suggested** and accept the suggestions, then do the same for E-commerce. *Point out:* `products`, `loyalty_customers` and `customers` are master data, `sales_receipts`, `receipt_lines`, `orders`, `order_items`, `payments` and `shipments` transactional, and `categories` and `carriers` reference data. Nothing changes until you accept, and a second run only fills gaps.

11. **Documents (UI, API and Assistant).** In each system's **Documents** folder, press **Upload** and select these files in **Upload a document**: `SAD-POS.docx`, `data-dictionary.xlsx` and `glossary.md` under POS, `SAD-Ecommerce.docx` under E-commerce. The **Status** column moves to **Indexed** (with the caption "Text extracted") once the background job has read each file. To link a document to a table (there is no button yet), with POS's folder open:

    ```js
    var files = (await api("GET", `/systems/${sys}/files`)).items;
    var tables = (await api("GET", `/systems/${sys}/schema`)).tables;
    var fileId = files.find((f) => f.name === "SAD-POS.docx").id;
    var tableId = tables.find((t) => t.name === "sales_receipts").id;
    await api("POST", `/files/${fileId}/object-links`, { object_type: "table", object_id: tableId });
    ```

    Then ask the Assistant: "How is a return recorded at the till?", "When is delivery free?" and "When is a delivery on time?". *Point out:* the answers come from the documents (a separate receipt with negative amounts; a standard order of 200 SAR or more, otherwise 20 SAR, and express is 35 SAR; delivered no later than the carrier's SLA days after shipping).

12. **KPIs (UI and Assistant).** Enter the KPIs in [`kpis.md`](kpis.md): **Add KPI** in each system's **KPIs** folder, and **Add cross-system KPI** in **Data Warehouse > KPIs**. Then press **Suggest KPIs** on the E-commerce **KPIs** page (or ask the Assistant: "Suggest KPIs for E-commerce"), and **Suggest cross-system KPIs** on **Data Warehouse > KPIs**. *Point out:* suggestions wait in the **Suggested** tab with the AI's rationale (open one to see the tables it is **based on**); accept or reject each one. Deleting an accepted suggestion moves it to **Rejected**. Only the **KPIs** tab (added by hand plus accepted) feeds the warehouse design. **Data Warehouse > KPIs** lists every KPI with where it is documented. Until the warehouse exists a KPI has only its formula in words.

13. **Set up Data Warehouse (UI).** Open **Data Warehouse > Set up Data Warehouse** and fill in the form: a **Target platform**, **First year** 2024 and **Last year** 2026 under **Date dimension**, the weekend days, and optionally **Include Hijri calendar attributes**. Press **Set up Data Warehouse**. *Point out:* Staging, Core, Mart, AI review, Lineage, Documents and DDL appear. The existing **KPIs** folder gains its **Checks** page.

14. **Staging (UI).** Open **Data Warehouse > Staging > Mappings** and press **Generate Staging Layer** (Staging has no Model page: its tables and columns are listed and edited on Mappings). *Point out:* one Staging Table per source table (`stg_pos_retail_loyalty_customers`, `stg_ecom_shop_customers`, ...) with translated types and audit columns, generated by software, not AI. Naming issues and review flags show on the same page, and Staging has its own **Checks** page.

15. **Core and Mart generation (UI, or Assistant).** In **Core > Model**, press **Generate Core layer** and wait for the background job (a status bar shows it running; the bell says "Core layer: N suggestions" when it ends). Open the **Suggested** tab: one row per change (Add a table with its columns, the date dimension, a column or an index; Change; Rename; Rename + Change; or Remove, which lists **Also removes**). A ⚠ marks a row that overwrites your hand edit. The model sends only what changes, so a rerun that has nothing to add says "No changes suggested". Anything it could not keep is listed in the collapsed **Skipped** section at the top, with the reason (the AI already had up to 3 rounds to fix it); **Dismiss** hides it. A waiting row whose target changed since reads **Out of date**: reject it. On PostgreSQL, SQL Server and Oracle the suggestions include indexes, named by DAWAM. Accept the dimensions first: a fact that needs a suggested dimension says "Accept core.dim_x first" until you do. Then, in **Mart > Model**, press **Generate Mart layer** (it waits until Core has an accepted fact) and accept its suggestions the same way. Or ask the Assistant: "Generate the Core layer"; it starts the same job and links to **Core > Model > Suggested** (asked for both layers, it starts Core only and tells you to accept Core first, then ask for Mart). Nothing changes until you accept. The run follows DAWAM's rules: Core models every staging table (from both systems); every Mart table is an aggregate or snapshot of Core facts that points at Core's dimensions (`core.dim_customer`), never a copy; every new name follows the naming rules (`fact_`, `dim_`, lower case); every foreign key takes its key's type (`bigint`, the date key `integer`); and every table and column gets a business description. Then explore **Core > Model**: **Tables** lists the tables; open one and choose **Columns** (the ⓘ on **Role** and **Details** explains each badge; a Core fact's foreign key shows its lookup, which opens **Core > Mappings**), edit a column with its pencil, then switch to **Keys and relationships** for primary, business and foreign keys, incoming relationships and **Indexes** (add, reorder or delete one). **Diagram** draws the star: drag tables around, click one for its details (columns with descriptions, indexes, relationships), and read the **Relationships** table under it. *Point out:* look for a conformed customer dimension and a conformed product dimension fed by both systems, facts for receipt lines, order items, payments and shipments, a store dimension and the date dimension. Then open **Data Warehouse > KPIs**: rule suggestions built from the new facts appear in **Suggested** with formula SQL and **Feasibility**.

16. **Link the KPIs (UI, or Assistant).** Open **Data Warehouse > KPIs**. Link each KPI to the measures it is computed from: open one (for example Net sales) and press **Edit links** in its side panel (or in the Edit KPI form), tick the Core or Mart columns, and **Save**; or press **Auto-link** in its row, or **Auto-link KPIs** in the header for every KPI without links (or ask the Assistant: "Link the KPIs"). Auto-link is a background job: when it ends, the **Link suggestions** tab lists one row per KPI with the columns it suggests, or "Can't be computed from the model" with a reason: **Needs redesign** (the data is in Staging, so generate Core or Mart again) or **Not in sources** (no Source System has it). **Accept**, **Edit** or **Reject** each row, or **Accept all**; nothing changes until you accept. A KPI the model can't compute yet (for example Omnichannel customer share) can instead be marked in Edit links with **The model can't compute this KPI yet** and a reason and a note of what is missing. After generating again, **Auto-link KPIs** reads again every waiting suggestion and the linked or marked KPIs, and suggests a change only where the answer differs from the current links. The job summary shows how many KPIs are **to review**, can't be computed or were skipped. The collapsed **Skipped** section explains why each KPI was skipped, and a suggestion the model has since outgrown reads **Out of date** (Reject only). *Point out:* the **Links** column shows **Supported**, **Needs mapping**, **Needs redesign**, **Not in sources** or **Not linked** for each KPI, and Auto-link stays disabled until Core or Mart has tables.

17. **Mappings (UI, or Assistant).** In **Core > Mappings**, press **Draft Core mappings** and wait for the background job (a strip shows it running; the bell says "Core mappings: N suggestions" when it ends). Open the **Suggested** tab: one row per change, grouped by table: a **new branch** with all its column mappings, a **new mapping** for a column a branch left unmapped, a **Table rule** (how the branches combine and the keys they match on), or a **change** (with a ⚠ when it overwrites a mapping you edited). A branch with a bad column is skipped whole and listed in the collapsed **Skipped** section with the reason; a waiting row whose table changed reads **Out of date** (Reject only). Open a row to read the branch SQL and its columns, or the value now beside the suggested one. Accept each table's branches before its Table rule: the rule says "Accept branch X first" until you do. Rejecting a branch also rejects the rows that need it, after a confirmation. Then, in **Mart > Mappings**, press **Draft Mart mappings** (it does not wait for Core's mappings) and accept its suggestions the same way: every Mart table reads Core only, never staging. Or ask the Assistant: "Draft the Core mappings"; it starts the same job and links to **Core > Mappings > Suggested** (it says the run is already going if one is). Nothing changes until you accept. To draft one table again, open it in **Mappings** and choose **Redraft mappings** from its ⋯ menu; a new run replaces the suggestions still waiting (a table run only that table's). Edit a mapping by hand and it shows an **edited** badge: a later run shows its change to that mapping with a ⚠. *Point out:* the conformed `dim_customer` and `dim_product` each get one branch per system (POS and E-commerce) and a Table rule: customers match on the loyalty number (`customers.loyalty_no` = `loyalty_customers.loyalty_no`), products on the SKU (`order_items.sku` = `products.sku`); a fact's foreign keys get lookups into their dimensions.

18. **Checks and AI review (UI and Assistant).** Open **Data Warehouse > Core > Checks**: the Checks score and grade and the trend. Press **Run checks** to score again. Each failed check lists its objects with **Explain**, and a fix button (**Edit in Model**, **Edit in Mappings**, ...) where there is one. Then open **Data Warehouse > KPIs > Checks**: the KPIs score, the **Coverage** (how many KPIs the model supports, by Source System) and five rule-based checks covering description, owner, links to measures, whether linked KPIs can be computed, and type comparisons in Formula SQL, with **Explain** and, where applicable, **Edit links**, **Open Mappings** or **Edit KPI**. The Data Warehouse's Checks score averages the scored areas among KPIs, Staging, Core and Mart. Then open **Data Warehouse > AI review** and press **Run AI review** (owners and editors), or ask the Assistant: "Review the Data Warehouse". A background job reviews every table and every KPI in batches, then each area, re-checks the previous review's findings and lists findings, high severity first, each under a fixed category. Owners and editors can **Dismiss** a finding in the latest review or **Restore** it from **Dismissed**. The score of KPIs, Staging, Core and Mart is computed from the findings by rules, each with a reason. Filter them by **Area** and **Category**, press **Explain** on one to ask the Assistant about it, and open an earlier review from **History**. *Point out:* the rule-based Checks score, computed by software, and the AI review are separate: the advisory AI review score is based on active findings, and the Checks score is computed separately.

19. **Lineage (UI).** Open **Data Warehouse > Lineage**, pick a KPI (for example Net sales) or a column, click a card for its details, and right-click a column to switch to its lineage (a source column's shows everything that depends on it). *Point out:* every DW column traces back to its source column, and PII follows the lineage.

20. **Exports (UI and Assistant).** In each **Source schema**, use **Data dictionary > Download (XLSX)**. In **Data Warehouse > DDL**, select a table and press **Download**, or use **Download all (.zip)** for the scripts and `run-all.sql`. In the **Data Warehouse** overview, use **Download > Documentation pack** and choose a ZIP or HTML. In **Core > Mappings**, choose **Export mapping sheet > Download XLSX** (also available in Staging and Mart). You can also ask the Assistant to save the Core mapping sheet to **Data Warehouse > Documents > Suggested**, then accept the file there. On PostgreSQL, SQL Server and Oracle, the DDL includes the model's indexes.

## Rebuilding the documents

The DOCX and XLSX files in `docs/` are built from the Markdown file of the same name, whose first line says the format (`<!-- build: docx -->`). After editing a source, rebuild from the repository root with [uv](https://docs.astral.sh/uv/) and commit both files:

```sh
uv run samples/build_docs.py samples/retail
```

The script declares its own dependencies (python-docx, openpyxl, fpdf2), so it needs nothing from DAWAM's environment. The output is deterministic: rebuilding unchanged sources gives identical files. `glossary.md` ships as Markdown and is not built; this scenario has no PDF.
