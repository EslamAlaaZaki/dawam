import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { openMenu } from "../test/menus";
import { currentLocation } from "../test/navigation";
import {
  apiError,
  json,
  renderApp,
  setCsrfCookie,
  type ApiRequest,
} from "../test/renderApp";

const WORKSPACE_ID = "11111111-1111-4111-8111-111111111111";
const API = `/api/v1/workspaces/${WORKSPACE_ID}`;
const DW = `${API}/data-warehouse`;
const PATH = `/workspaces/${WORKSPACE_ID}`;

const ADA = {
  id: "8d6f1c1e-1f43-4c1b-9b8f-5a1f2b3c4d5e",
  email: "ada@example.com",
  display_name: "Ada Lovelace",
  system_role: "user",
  must_change_password: false,
};

function workspace(role: "viewer" | "editor") {
  return {
    id: WORKSPACE_ID,
    name: "Retail DW",
    description: "",
    domain: "",
    role,
    permissions: role === "viewer" ? ["workspace.view"] : ["dw_schema.edit", "workspace.view"],
    status: "active",
    archived_at: null,
    version: 1,
    created_at: "2026-01-05T09:00:00Z",
    updated_at: "2026-01-05T09:00:00Z",
  };
}

const CUSTOMER = "a0000000-0000-4000-8000-000000000001";
const SALES = "a0000000-0000-4000-8000-000000000002";
const DATE = "a0000000-0000-4000-8000-000000000003";
const BRANCH_A = "b0000000-0000-4000-8000-00000000000a";
const BRANCH_B = "b0000000-0000-4000-8000-00000000000b";
const COL_NAME = "c0000000-0000-4000-8000-000000000001";
const COL_EMAIL = "c0000000-0000-4000-8000-000000000002";
const COL_LOADED = "c0000000-0000-4000-8000-000000000003";

function summary(id: string, name: string, kind: string, extra = {}) {
  return {
    id,
    layer: "core",
    name,
    kind,
    fact_type: null,
    grain: null,
    is_aggregate: false,
    scd_type: null,
    is_conformed: false,
    description: "",
    column_count: 3,
    version: 1,
    naming_violation_count: 0,
    review_flag_count: 0,
    status: "present",
    ...extra,
  };
}

const COVERAGE = {
  layers: [
    {
      layer: "core",
      tables: [
        { table_id: CUSTOMER, table_name: "dim_customer", layer: "core", coverage: { total: 2, covered: 1, percent: 50, system: 1 }, branch_count: 0 },
        { table_id: SALES, table_name: "fact_sales", layer: "core", coverage: { total: 4, covered: 4, percent: 100, system: 1 }, branch_count: 2 },
        { table_id: DATE, table_name: "dim_date", layer: "core", coverage: { total: 0, covered: 0, percent: 0, system: 0 }, branch_count: 0 },
      ],
      coverage: { total: 6, covered: 5, percent: 83, system: 2 },
    },
    { layer: "mart", tables: [], coverage: { total: 0, covered: 0, percent: 0, system: 0 } },
  ],
  coverage: { total: 6, covered: 5, percent: 83, system: 2 },
};

const problem = (code: string, layer = "core") => ({
  severity: "warning",
  code,
  message: code,
  table_id: SALES,
  table_name: "fact_sales",
  layer,
  column_id: null,
  column_name: null,
  branch_id: null,
  branch_name: null,
});

// Two type warnings in Core; the unmapped column and the Mart one are not type warnings.
const VALIDATION = {
  problems: [
    problem("may_truncate"),
    problem("nullable_into_required"),
    problem("unmapped_column"),
    problem("may_truncate", "mart"),
  ],
  error_count: 0,
  warning_count: 4,
  coverage: COVERAGE,
};

function col(id: string, name: string, type: string, version: number, sql = "", extra = {}) {
  return {
    id: type === "unmapped" ? null : `m-${id}`,
    column_id: id,
    column_name: name,
    mapping_type: type,
    rule_text: "",
    sql_expression: sql,
    inputs: [],
    uses: [],
    validation: { unparsed: false, errors: [] },
    version,
    ...extra,
  };
}

function mapping(tableId: string, name: string, extra = {}) {
  return {
    table_id: tableId,
    table_name: name,
    layer: "core",
    source_layer: "staging",
    integration_rule: null,
    match_keys: [],
    notes: "",
    version: 1,
    columns: [],
    is_aggregate: false,
    branches: [],
    coverage: [],
    sql: null,
    ...extra,
  };
}

// A table without branches: one unmapped column, one system column.
const CUSTOMER_MAPPING = mapping(CUSTOMER, "dim_customer", {
  columns: [
    col(COL_NAME, "full_name", "unmapped", 0),
    col(COL_EMAIL, "email", "direct", 2, "stg_cbs_customers.email", {
      validation: {
        unparsed: false,
        errors: [{ code: "type_truncation", message: "varchar(80) is cut to varchar(40)" }],
      },
    }),
    col(COL_LOADED, "_loaded_at", "system", 1),
  ],
});

// A table with two branches; the second one has an unmapped column.
const SALES_MAPPING = mapping(SALES, "fact_sales", {
  integration_rule: "Prefer the Core Banking value",
  match_keys: ["customer_nk"],
  branches: [
    {
      id: BRANCH_A,
      ordinal: 1,
      name: "Core Banking",
      driving_input: "stg_cbs_sales s",
      joins: "JOIN stg_cbs_customers c ON c.id = s.customer_id",
      filters: "s.deleted = 0",
      group_by: null,
      having: null,
      version: 1,
      columns: [col(COL_NAME, "amount", "direct", 1, "s.amount")],
      errors: [],
    },
    {
      id: BRANCH_B,
      ordinal: 2,
      name: "Web Shop",
      driving_input: "stg_web_orders o",
      joins: "",
      filters: "",
      group_by: null,
      having: null,
      version: 1,
      columns: [col(COL_NAME, "amount", "unmapped", 1)],
      errors: [],
    },
  ],
});

const DETAIL = (id: string, name: string) => ({
  ...summary(id, name, "dimension"),
  columns: [
    {
      id: COL_NAME,
      table_id: id,
      name: "full_name",
      ordinal: 1,
      data_type: { type: "string", length: 80 },
      is_nullable: true,
      role: "attribute",
      is_system: false,
      version: 1,
      naming_violations: [],
      review_flags: [],
      status: "present",
      pii_note: "Name of a person",
    },
  ],
  naming_violations: [],
});

interface Options {
  role?: "viewer" | "editor";
  saveBranch?: (r: ApiRequest) => Response;
  updateBranch?: (r: ApiRequest) => Response;
  salesMapping?: () => Response;
  saveTable?: (r: ApiRequest) => Response;
  tableMapping?: () => Response;
  suggestions?: unknown[];
  draftJob?: unknown;
  startDraft?: (r: ApiRequest) => Response;
  accept?: (r: ApiRequest) => Response;
  skipped?: unknown[];
  coverage?: unknown;
}

const RUN = "d0000000-0000-4000-8000-000000000001";

function draftJob(extra = {}) {
  return {
    job_id: RUN,
    title: "Draft the Core mappings",
    status: "succeeded",
    error: null,
    suggestions: 2,
    tables: null,
    done: 3,
    total: 3,
    created_by: ADA.id,
    created_at: "2026-01-05T09:00:00Z",
    finished_at: "2026-01-05T09:02:00Z",
    ...extra,
  };
}

const NEW_BRANCH = "e0000000-0000-4000-8000-000000000001";
const NEW_RULE = "e0000000-0000-4000-8000-000000000002";

function suggestion(id: string, kind: string, extra = {}) {
  return {
    id,
    layer: "core",
    kind,
    position: 0,
    table_id: CUSTOMER,
    table_name: "dim_customer",
    table_kind: "dimension",
    branch_count: 0,
    branch_name: null,
    column_name: null,
    depends_on: [],
    branch: null,
    mapping: null,
    current: null,
    rule: null,
    job_id: RUN,
    created_at: "2026-01-05T09:02:00Z",
    ...extra,
  };
}

// A new branch of dim_customer, and its table rule, which needs the branch.
const SUGGESTIONS = [
  suggestion(NEW_BRANCH, "branch", {
    branch_name: "cbs_customers",
    branch: {
      name: "cbs_customers",
      driving_input: "stg_cbs_customers c",
      joins: "",
      filters: "",
      group_by: null,
      having: null,
      columns: [
        {
          column_name: "full_name",
          data_type: { type: "string", length: 80 },
          mapping_type: "derived",
          sql_expression: "TRIM(c.name)",
          rule_text: "",
          lookup: null,
        },
        {
          column_name: "email",
          data_type: { type: "string", length: 200 },
          mapping_type: "unmapped",
          sql_expression: "",
          rule_text: "",
          lookup: null,
        },
      ],
    },
  }),
  suggestion(NEW_RULE, "rule", {
    position: 1,
    depends_on: [NEW_BRANCH],
    rule: { integration_rule: "Core Banking wins.", match_keys: ["customer_no"] },
  }),
];

function backend(options: Options = {}) {
  return (r: ApiRequest) => {
    const key = `${r.method} ${r.path}`;
    switch (key) {
      case "GET /api/v1/me":
        return json(ADA);
      case `GET ${API}`:
        return json(workspace(options.role ?? "viewer"));
      case `GET ${API}/members`:
        return json({ items: [] });
      case `GET ${DW}`:
        return json({ set_up: true, target_platform: "postgresql", version: 1 });
      case `GET ${API}/systems`:
        return json({ items: [], next_cursor: null });
      case `GET ${DW}/coverage`:
        return json(options.coverage ?? COVERAGE);
      case `GET ${DW}/validation`:
        return json(VALIDATION);
      case `GET ${DW}/tables`:
        return json({
          items: [
            summary(CUSTOMER, "dim_customer", "dimension", { scd_type: 2, is_conformed: true }),
            summary(SALES, "fact_sales", "fact"),
            summary(DATE, "dim_date", "generated"),
          ],
        });
      case `GET ${DW}/tables/${CUSTOMER}`:
        return json(DETAIL(CUSTOMER, "dim_customer"));
      case `GET ${DW}/tables/${SALES}`:
        return json(DETAIL(SALES, "fact_sales"));
      case `GET ${DW}/tables/${CUSTOMER}/mapping`:
        return options.tableMapping?.() ?? json(CUSTOMER_MAPPING);
      case `GET ${DW}/tables/${SALES}/mapping`:
        return options.salesMapping?.() ?? json(SALES_MAPPING);
      case `PATCH ${DW}/tables/${SALES}/mapping/branches/${BRANCH_A}`:
        return options.updateBranch?.(r);
      case `PUT ${DW}/tables/${CUSTOMER}/mapping/columns/${COL_NAME}`:
        return options.saveTable?.(r);
      case `PUT ${DW}/tables/${SALES}/mapping/branches/${BRANCH_B}/columns/${COL_NAME}`:
        return options.saveBranch?.(r);
      case `GET ${DW}/mapping-drafts/core`:
        return json({ job: options.draftJob ?? null, blocked: null });
      case `POST ${DW}/mapping-drafts/core`:
        return options.startDraft?.(r);
      case `GET ${DW}/skipped-actions`:
        return json({
          items: r.query.source === "mapping" ? (options.skipped ?? []) : [],
        });
      case `POST ${DW}/skipped-actions/dismiss`:
        options.skipped = [];
        return new Response(null, { status: 204 });
      case `GET ${DW}/mapping-suggestions`:
        return json({ items: options.suggestions ?? [] });
      case `POST ${DW}/mapping-suggestions/${NEW_BRANCH}/accept`:
      case `POST ${DW}/mapping-suggestions/${NEW_RULE}/accept`:
        return options.accept?.(r);
    }
    return undefined;
  };
}

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

const core = (extra = "") => `${PATH}?folder=dw/core/mappings${extra}`;

describe("the Core and Mart Mappings page", () => {
  it("shows the Layer's coverage and its tables", async () => {
    renderApp(backend(), core());

    expect(await screen.findByRole("heading", { name: /Core mappings/ })).toBeInTheDocument();
    expect(screen.getByText("In progress")).toBeInTheDocument();
    const coverage = screen.getByRole("region", { name: "Coverage" });
    // System columns count as covered on the Layer card: (5 + 2) of (6 + 2).
    expect(within(coverage).getByText("7 of 8 columns")).toBeInTheDocument();
    expect(coverage).toHaveTextContent("87%");
    expect(within(coverage).getByText("5 mapped")).toBeInTheDocument();
    expect(within(coverage).getByText("2 system")).toBeInTheDocument();
    expect(within(coverage).getByText("1 unmapped")).toBeInTheDocument();
    expect(within(coverage).getByRole("group", { name: "Core tables" })).toHaveTextContent("3");
    expect(within(coverage).getByText("1 fully mapped")).toBeInTheDocument();
    expect(within(coverage).getByRole("group", { name: "Multi-system" })).toHaveTextContent(
      "1tables with 2+ branches",
    );
    expect(await within(coverage).findByText("2")).toBeInTheDocument();
    expect(within(coverage).getByRole("group", { name: "Warnings" })).toHaveTextContent(
      "2type may not fit",
    );

    const tree = screen.getByRole("list", { name: "Core tables" });
    expect(within(tree).getByRole("button", { name: /^Dimensions/ })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    expect(within(tree).getByRole("button", { name: /^Facts/ })).toBeInTheDocument();
    const customer = within(tree).getByRole("button", { name: "dim_customer" });
    expect(customer).toHaveAttribute("aria-current", "true");
    const row = (name: string) => within(tree).getByRole("button", { name }).closest("li")!;
    expect(row("dim_customer")).toHaveTextContent("50%");
    expect(within(row("dim_customer")).getByRole("img", { name: "Partly mapped" })).toBeInTheDocument();
    expect(row("fact_sales")).toHaveTextContent("100%");
    expect(within(row("fact_sales")).getByRole("img", { name: "Fully mapped" })).toBeInTheDocument();
    expect(row("dim_date")).not.toHaveTextContent("%");
    expect(within(row("dim_date")).getByRole("img", { name: "Generated" })).toBeInTheDocument();
    const legend = screen.getByRole("list", { name: "Legend" });
    expect(within(legend).getByText("Generated")).toBeInTheDocument();
  });

  it("collapses a group, and searches the tree by table name", async () => {
    renderApp(backend(), core());

    const tree = await screen.findByRole("list", { name: "Core tables" });
    fireEvent.click(within(tree).getByRole("button", { name: /^Facts/ }));
    expect(within(tree).queryByRole("button", { name: "fact_sales" })).not.toBeInTheDocument();

    // A search forces matching groups open and hides the others.
    fireEvent.change(screen.getByLabelText("Search by name"), { target: { value: "sales" } });
    expect(within(tree).getByRole("button", { name: "fact_sales" })).toBeInTheDocument();
    expect(within(tree).queryByRole("button", { name: "dim_customer" })).not.toBeInTheDocument();
    expect(within(tree).queryByRole("button", { name: /^Dimensions/ })).not.toBeInTheDocument();

    // The chosen table is hidden by the search, so the first match shows.
    expect(screen.getByRole("region", { name: "Mappings of fact_sales" })).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Search by name"), { target: { value: "zzz" } });
    expect(screen.getAllByText("No table matches.")).toHaveLength(2);
    expect(screen.queryByRole("region", { name: /^Mappings of/ })).not.toBeInTheDocument();
  });

  it("searches the tree by column name as well as table name", async () => {
    renderApp(backend(), core());

    const tree = await screen.findByRole("list", { name: "Core tables" });
    const search = screen.getByLabelText("Search by name");
    expect(search).toHaveAttribute("placeholder", "A table or column");
    fireEvent.change(search, { target: { value: "full_name" } });
    expect(await within(tree).findByRole("button", { name: "dim_customer" })).toBeInTheDocument();
    expect(within(tree).getByRole("button", { name: "fact_sales" })).toBeInTheDocument();
    expect(within(tree).queryByRole("button", { name: "dim_date" })).not.toBeInTheDocument();
  });

  it("selects a table and shows its columns, validation and the unmapped state", async () => {
    renderApp(backend(), core());

    const region = await screen.findByRole("region", { name: "Mappings of dim_customer" });
    expect(await within(region).findByText("1 of 2 columns covered")).toBeInTheDocument();
    const rows = await within(region).findByRole("list", { name: "Column mappings" });
    expect(within(rows).getByText("Not mapped yet")).toBeInTheDocument();
    expect(within(rows).getByText("stg_cbs_customers.email")).toBeInTheDocument();
    expect(within(rows).getByText("varchar(80) is cut to varchar(40)")).toBeInTheDocument();
    expect(within(rows).getByText("Unmapped")).toBeInTheDocument();
    // The type and the PII icon come from the table's column.
    expect(await within(rows).findByRole("img", { name: "PII" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "fact_sales" }));
    expect(
      await screen.findByRole("region", { name: "Mappings of fact_sales" }),
    ).toBeInTheDocument();
  });

  it("preselects the table named in the URL", async () => {
    renderApp(backend(), core(`&table=${SALES}`));

    expect(
      await screen.findByRole("region", { name: "Mappings of fact_sales" }),
    ).toBeInTheDocument();
  });

  it("shows a branch tab per branch with its read-only SQL, and the integration rule", async () => {
    renderApp(backend(), core(`&table=${SALES}`));

    const region = await screen.findByRole("region", { name: "Mappings of fact_sales" });
    expect(await within(region).findByText("Prefer the Core Banking value")).toBeInTheDocument();
    expect(within(region).getByText("customer_nk")).toBeInTheDocument();
    const sql = within(region).getByLabelText("Branch SQL");
    expect(sql).toHaveTextContent("FROM stg_cbs_sales s");
    expect(sql).toHaveTextContent("WHERE s.deleted = 0");
    expect(within(region).getByText("s.amount")).toBeInTheDocument();

    fireEvent.mouseDown(within(region).getByRole("tab", { name: "Web Shop" }), { button: 0 });
    expect(await within(region).findByLabelText("Branch SQL")).toHaveTextContent(
      "FROM stg_web_orders o",
    );
    expect(within(region).getByText("Not mapped yet")).toBeInTheDocument();
  });

  it("offers no branch query Edit to a viewer", async () => {
    renderApp(backend(), core(`&table=${SALES}`));
    const viewerRegion = await screen.findByRole("region", { name: "Mappings of fact_sales" });
    await within(viewerRegion).findByLabelText("Branch SQL");
    expect(
      within(viewerRegion).queryByRole("button", { name: /Edit the query/ }),
    ).not.toBeInTheDocument();
  });

  it("saves the five query fields and the version through the branch endpoint", async () => {
    const [first, second] = SALES_MAPPING.branches as Record<string, unknown>[];
    const edited = {
      ...SALES_MAPPING,
      branches: [{ ...first, filters: "s.deleted = 1", version: 2 }, second],
    };
    let saved = false;
    const requests = renderApp(
      backend({
        role: "editor",
        updateBranch: () => {
          saved = true;
          return json(edited);
        },
        salesMapping: () => json(saved ? edited : SALES_MAPPING),
      }),
      core(`&table=${SALES}`),
    );
    const region = await screen.findByRole("region", { name: "Mappings of fact_sales" });

    fireEvent.click(
      await within(region).findByRole("button", { name: "Edit the query of Core Banking" }),
    );
    const form = screen.getByRole("form", { name: "Query of Core Banking" });
    expect(within(form).getByLabelText("From")).toHaveValue("stg_cbs_sales s");
    expect(within(form).getByLabelText("Joins")).toHaveValue(
      "JOIN stg_cbs_customers c ON c.id = s.customer_id",
    );
    fireEvent.change(within(form).getByLabelText("Where"), {
      target: { value: "s.deleted = 1" },
    });
    fireEvent.click(within(form).getByRole("button", { name: "Save query" }));

    await waitFor(() => expect(requests.some((r) => r.method === "PATCH")).toBe(true));
    expect(requests.find((r) => r.method === "PATCH")?.body).toEqual({
      version: 1,
      driving_input: "stg_cbs_sales s",
      joins: "JOIN stg_cbs_customers c ON c.id = s.customer_id",
      filters: "s.deleted = 1",
      group_by: "",
      having: "",
    });
    await waitFor(() => expect(screen.queryByRole("form")).not.toBeInTheDocument());
    expect(await within(region).findByLabelText("Branch SQL")).toHaveTextContent(
      "WHERE s.deleted = 1",
    );
  });

  it("shows a branch save error; on a version conflict it refetches and keeps the draft", async () => {
    const requests = renderApp(
      backend({
        role: "editor",
        updateBranch: () => apiError(409, "version_conflict", "Someone else changed this."),
      }),
      core(`&table=${SALES}`),
    );
    const region = await screen.findByRole("region", { name: "Mappings of fact_sales" });
    fireEvent.click(
      await within(region).findByRole("button", { name: "Edit the query of Core Banking" }),
    );
    const form = screen.getByRole("form", { name: "Query of Core Banking" });
    fireEvent.change(within(form).getByLabelText("Where"), { target: { value: "my draft" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save query" }));

    expect(await within(form).findByText("Someone else changed this.")).toBeInTheDocument();
    const mappingGets = () =>
      requests.filter((r) => r.method === "GET" && r.path === `${DW}/tables/${SALES}/mapping`);
    await waitFor(() => expect(mappingGets().length).toBeGreaterThan(1));
    expect(
      within(screen.getByRole("form", { name: "Query of Core Banking" })).getByLabelText("Where"),
    ).toHaveValue("my draft");
  });

  it("opens the column named in the URL, for an editor", async () => {
    renderApp(
      backend({ role: "editor" }),
      core(`&table=${CUSTOMER}&column=${COL_EMAIL}`),
    );

    expect(
      await screen.findByRole("form", { name: "Mapping of email" }),
    ).toBeInTheDocument();
  });

  it("does not reopen the linked column when switching away and back", async () => {
    renderApp(
      backend({ role: "editor" }),
      core(`&table=${CUSTOMER}&column=${COL_EMAIL}`),
    );

    await screen.findByRole("form", { name: "Mapping of email" });
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    fireEvent.click(screen.getByRole("button", { name: /fact_sales/ }));
    await screen.findByRole("region", { name: "Mappings of fact_sales" });
    fireEvent.click(screen.getByRole("button", { name: /dim_customer/ }));
    await screen.findByRole("region", { name: "Mappings of dim_customer" });
    expect(screen.queryByRole("form")).toBeNull();
  });

  it("shows a generated table as needing no mapping", async () => {
    renderApp(backend(), core(`&table=${DATE}`));

    expect(await screen.findByText("Generated table, no mapping needed")).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Column mappings" })).not.toBeInTheDocument();
  });

  it("keeps rows read-only for a viewer", async () => {
    renderApp(backend(), core());

    const rows = await screen.findByRole("list", { name: "Column mappings" });
    expect(within(rows).queryByRole("button")).not.toBeInTheDocument();
  });

  it("opens one row at a time for an editor, never a system column, and cancels", async () => {
    renderApp(backend({ role: "editor" }), core());

    const rows = await screen.findByRole("list", { name: "Column mappings" });
    expect(within(rows).queryByRole("button", { name: /_loaded_at/ })).not.toBeInTheDocument();

    fireEvent.click(within(rows).getByRole("button", { name: "Edit mapping of full_name" }));
    const dialog = screen.getByRole("dialog", { name: "Edit mapping" });
    expect(within(dialog).getByRole("form", { name: "Mapping of full_name" })).toBeInTheDocument();
    expect(dialog).toHaveTextContent("dim_customer.full_name");
    expect(dialog).toHaveTextContent("Table mapping");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    fireEvent.click(within(rows).getByRole("button", { name: "Edit mapping of email" }));
    expect(screen.getByRole("form", { name: "Mapping of email" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
  });

  it("saves a table-level mapping through the table column endpoint", async () => {
    const requests = renderApp(
      backend({ role: "editor", saveTable: () => json(CUSTOMER_MAPPING) }),
      core(),
    );
    const rows = await screen.findByRole("list", { name: "Column mappings" });

    fireEvent.click(within(rows).getByRole("button", { name: "Edit mapping of full_name" }));
    const form = screen.getByRole("form", { name: "Mapping of full_name" });
    fireEvent.click(within(form).getByRole("radio", { name: "Direct" }));
    expect(within(form).getByText("Copy one input column as it is.")).toBeInTheDocument();
    fireEvent.change(within(form).getByLabelText("SQL expression"), {
      target: { value: "stg_cbs_customers.name" },
    });
    fireEvent.click(within(form).getByRole("button", { name: "Save mapping" }));

    await waitFor(() => expect(requests.some((r) => r.method === "PUT")).toBe(true));
    expect(requests.find((r) => r.method === "PUT")?.body).toEqual({
      mapping_type: "direct",
      rule_text: "",
      sql_expression: "stg_cbs_customers.name",
      version: 0,
    });
    await waitFor(() => expect(screen.queryByRole("form")).not.toBeInTheDocument());
  });

  it("saves a branch mapping through the branch column endpoint", async () => {
    const requests = renderApp(
      backend({ role: "editor", saveBranch: () => json(SALES_MAPPING) }),
      core(`&table=${SALES}`),
    );
    const region = await screen.findByRole("region", { name: "Mappings of fact_sales" });
    fireEvent.mouseDown(await within(region).findByRole("tab", { name: "Web Shop" }), {
      button: 0,
    });

    fireEvent.click(await within(region).findByRole("button", { name: "Edit mapping of amount" }));
    const form = screen.getByRole("form", { name: "Mapping of amount" });
    // A branch can mark a column NULL.
    expect(within(form).getByRole("radio", { name: "Not in branch" })).toBeInTheDocument();
    fireEvent.click(within(form).getByRole("radio", { name: "Direct" }));
    fireEvent.change(within(form).getByLabelText("SQL expression"), {
      target: { value: "o.total" },
    });
    fireEvent.click(within(form).getByRole("button", { name: "Save mapping" }));

    await waitFor(() => expect(requests.some((r) => r.method === "PUT")).toBe(true));
    expect(requests.find((r) => r.method === "PUT")?.path).toContain(`/branches/${BRANCH_B}/`);
    expect(requests.find((r) => r.method === "PUT")?.body).toMatchObject({
      mapping_type: "direct",
      sql_expression: "o.total",
      version: 1,
    });
  });

  it("does not carry a branch's edits over to another branch's row", async () => {
    renderApp(backend({ role: "editor" }), core(`&table=${SALES}`));
    const region = await screen.findByRole("region", { name: "Mappings of fact_sales" });

    fireEvent.click(await within(region).findByRole("button", { name: "Edit mapping of amount" }));
    fireEvent.change(screen.getByLabelText("SQL expression"), { target: { value: "edited" } });
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    fireEvent.mouseDown(within(region).getByRole("tab", { name: "Web Shop" }), { button: 0 });
    fireEvent.click(await within(region).findByRole("button", { name: "Edit mapping of amount" }));

    const form = screen.getByRole("form", { name: "Mapping of amount" });
    expect(within(form).getByRole("radio", { name: "Unmapped" })).toHaveAttribute(
      "aria-checked",
      "true",
    );
    expect(within(form).getByLabelText("SQL expression")).toHaveValue("");
  });

  it("shows a save error in the row; on a version conflict it refetches and keeps the draft", async () => {
    let reads = 0;
    const requests = renderApp(
      backend({
        role: "editor",
        saveTable: () => apiError(409, "version_conflict", "Someone else changed this."),
        tableMapping: () => {
          reads += 1;
          return json({
            ...CUSTOMER_MAPPING,
            columns: [
              col(COL_NAME, "full_name", "unmapped", reads),
              ...CUSTOMER_MAPPING.columns.slice(1),
            ],
          });
        },
      }),
      core(),
    );
    const rows = await screen.findByRole("list", { name: "Column mappings" });
    fireEvent.click(within(rows).getByRole("button", { name: "Edit mapping of full_name" }));
    const form = screen.getByRole("form", { name: "Mapping of full_name" });
    fireEvent.click(within(form).getByRole("radio", { name: "Derived" }));
    fireEvent.change(within(form).getByLabelText("SQL expression"), { target: { value: "my draft" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save mapping" }));

    expect(await within(form).findByText("Someone else changed this.")).toBeInTheDocument();
    const mappingGets = () =>
      requests.filter((r) => r.method === "GET" && r.path === `${DW}/tables/${CUSTOMER}/mapping`);
    await waitFor(() => expect(mappingGets().length).toBeGreaterThan(1));
    const after = screen.getByRole("form", { name: "Mapping of full_name" });
    expect(within(after).getByLabelText("SQL expression")).toHaveValue("my draft");
    expect(within(after).getByText("Someone else changed this.")).toBeInTheDocument();
  });

  it("offers XLSX and CSV downloads for the Layer", async () => {
    renderApp(backend(), core());

    openMenu(await screen.findByRole("button", { name: /Export mapping sheet/ }));
    expect(await screen.findByRole("menuitem", { name: /Download XLSX/ })).toHaveAttribute(
      "href",
      `${DW}/mapping-sheet?layer=core&format=xlsx`,
    );
    expect(screen.getByRole("menuitem", { name: /Download CSV/ })).toHaveAttribute(
      "href",
      `${DW}/mapping-sheet?layer=core&format=csv`,
    );
  });

  it("uses the Mart wording and Layer for the Mart page", async () => {
    renderApp(backend(), `${PATH}?folder=dw/mart/mappings`);

    expect(await screen.findByRole("heading", { name: /Mart mappings/ })).toBeInTheDocument();
    expect(screen.queryByText(/How every Mart column is built/)).toBeNull();
  });

  it("links from the Model page to the Mappings page with the table selected", async () => {
    renderApp(backend(), `${PATH}?folder=dw/core/model`);

    fireEvent.click(await screen.findByRole("button", { name: "fact_sales" }));
    expect(screen.queryByRole("button", { name: "Mappings" })).not.toBeInTheDocument();
    fireEvent.click(await screen.findByRole("link", { name: "Open in Mappings" }));

    expect(currentLocation()).toBe(
      `${PATH}?${new URLSearchParams({ folder: "dw/core/mappings", table: SALES })}`,
    );
    expect(
      await screen.findByRole("region", { name: "Mappings of fact_sales" }),
    ).toBeInTheDocument();
  });
});

describe("mapping drafts on the Mappings page", () => {
  it("counts the waiting suggestions and marks their tables", async () => {
    renderApp(
      backend({ role: "editor", suggestions: SUGGESTIONS, draftJob: draftJob() }),
      core(),
    );

    const waiting = await screen.findByRole("group", { name: "Waiting in Suggested" });
    await waitFor(() => expect(waiting).toHaveTextContent("2"));
    expect(screen.getByRole("tab", { name: /Suggested/ })).toHaveTextContent("2");
    const tree = screen.getByRole("list", { name: "Core tables" });
    const row = within(tree).getByRole("button", { name: "dim_customer" }).closest("li")!;
    expect(within(row).getByRole("img", { name: "Suggestions waiting" })).toBeInTheDocument();
    const region = await screen.findByRole("region", { name: "Mappings of dim_customer" });
    expect(within(region).getByRole("button", { name: /2 suggested/ })).toBeInTheDocument();
    expect(within(region).getByText(/No branch yet/)).toBeInTheDocument();
  });

  it("lists the suggestions; a table rule waits for its branch, which is accepted", async () => {
    const requests = renderApp(
      backend({
        role: "editor",
        suggestions: SUGGESTIONS,
        draftJob: draftJob(),
        accept: () => new Response(null, { status: 204 }),
      }),
      core("&tab=suggested"),
    );

    const table = await screen.findByRole("table", { name: "Suggested mappings" });
    const rows = within(table).getAllByRole("row");
    const branch = rows.find((r) => r.textContent?.includes("New branch"))!;
    const rule = rows.find((r) => r.textContent?.includes("Table rule"))!;
    expect(branch).toHaveTextContent("cbs_customers");
    expect(branch).toHaveTextContent("1 column");
    expect(rule).toHaveTextContent("customer_no");
    expect(within(rule).getByRole("button", { name: "Accept" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );

    fireEvent.click(within(branch).getByRole("button", { name: "Accept" }));

    await waitFor(() =>
      expect(requests.some((r) => r.path.endsWith(`/${NEW_BRANCH}/accept`))).toBe(true),
    );
  });

  it("shows why an accept was refused", async () => {
    renderApp(
      backend({
        role: "editor",
        suggestions: SUGGESTIONS,
        accept: () =>
          apiError(
            409,
            "suggestion_stale",
            "The mappings changed since this was suggested: reject it, or redraft dim_customer.",
          ),
      }),
      core("&tab=suggested"),
    );
    const table = await screen.findByRole("table", { name: "Suggested mappings" });
    const branch = within(table)
      .getAllByRole("row")
      .find((r) => r.textContent?.includes("New branch"))!;

    fireEvent.click(within(branch).getByRole("button", { name: "Accept" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("redraft dim_customer");
  });

  it("drafts the Layer, after a confirmation while suggestions wait", async () => {
    const requests = renderApp(
      backend({
        role: "editor",
        suggestions: SUGGESTIONS,
        startDraft: () => json(draftJob({ status: "queued", finished_at: null }), 202),
      }),
      core(),
    );
    await screen.findByRole("group", { name: "Waiting in Suggested" });
    await screen.findByRole("tab", { name: /Suggested.*2/ });

    fireEvent.click(screen.getByRole("button", { name: "Draft Core mappings" }));
    const dialog = await screen.findByRole("dialog", { name: "Draft the Core mappings again?" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Draft" }));

    await waitFor(() =>
      expect(requests.some((r) => r.method === "POST" && r.path.endsWith("/mapping-drafts/core"))).toBe(
        true,
      ),
    );
    expect(requests.find((r) => r.path.endsWith("/mapping-drafts/core") && r.method === "POST")?.body).toEqual({});
  });

  it("counts the tables with unmapped columns and drafts only those", async () => {
    const requests = renderApp(
      backend({
        role: "editor",
        startDraft: () => json(draftJob({ status: "queued", tables: ["core.dim_customer"] }), 202),
      }),
      core(),
    );
    await screen.findByRole("button", { name: "Draft Core mappings" });

    openMenu(screen.getByRole("button", { name: "Draft options" }));
    const all = await screen.findByRole("menuitem", { name: /All tables/ });
    expect(all).toHaveTextContent("3");
    expect(all).toHaveTextContent("Drafts every table of the Layer.");
    const unmapped = screen.getByRole("menuitem", { name: /Tables with unmapped columns/ });
    expect(unmapped).toHaveTextContent("1");
    expect(unmapped).toHaveTextContent("Drafts only the tables that still have unmapped columns.");
    fireEvent.click(unmapped);

    await waitFor(() =>
      expect(requests.find((r) => r.method === "POST")?.body).toEqual({ tables: [CUSTOMER] }),
    );
  });

  it("confirms the unmapped choice in the singular while a suggestion waits", async () => {
    renderApp(
      backend({
        role: "editor",
        suggestions: SUGGESTIONS,
        startDraft: () => json(draftJob({ status: "queued" }), 202),
      }),
      core(),
    );
    await screen.findByRole("tab", { name: /Suggested.*2/ });

    openMenu(screen.getByRole("button", { name: "Draft options" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: /Tables with unmapped columns/ }));

    const dialog = await screen.findByRole("dialog", { name: "Draft the Core mappings again?" });
    expect(dialog).toHaveTextContent("for the 1 table to draft");
  });

  it("disables the arrow while a run is active", async () => {
    renderApp(
      backend({
        role: "editor",
        draftJob: draftJob({ status: "running", done: 1, finished_at: null }),
      }),
      core(),
    );
    await screen.findByRole("status");

    expect(screen.getByRole("button", { name: "Draft options" })).toBeDisabled();
  });

  it("drafts the whole Layer from the All tables choice", async () => {
    const requests = renderApp(
      backend({ role: "editor", startDraft: () => json(draftJob({ status: "queued" }), 202) }),
      core(),
    );
    await screen.findByRole("button", { name: "Draft Core mappings" });

    openMenu(screen.getByRole("button", { name: "Draft options" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: /All tables/ }));

    await waitFor(() => expect(requests.find((r) => r.method === "POST")?.body).toEqual({}));
  });

  it("disables the unmapped choice when every column is mapped", async () => {
    const mapped = {
      ...COVERAGE,
      layers: COVERAGE.layers.map((l) => ({
        ...l,
        tables: l.tables.map((t) => ({ ...t, coverage: { ...t.coverage, covered: t.coverage.total } })),
      })),
    };
    renderApp(backend({ role: "editor", coverage: mapped }), core());
    await screen.findByRole("button", { name: "Draft Core mappings" });

    openMenu(screen.getByRole("button", { name: "Draft options" }));
    const unmapped = await screen.findByRole("menuitem", { name: /Tables with unmapped columns/ });
    expect(unmapped).toHaveAttribute("aria-disabled", "true");
    expect(unmapped).toHaveTextContent("0");
  });

  it("redrafts one table from its menu", async () => {
    const requests = renderApp(
      backend({
        role: "editor",
        startDraft: () => json(draftJob({ status: "queued", tables: ["core.fact_sales"] }), 202),
      }),
      core(`&table=${SALES}`),
    );
    const region = await screen.findByRole("region", { name: "Mappings of fact_sales" });

    openMenu(within(region).getByRole("button", { name: "Table actions" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Redraft mappings" }));

    await waitFor(() =>
      expect(requests.find((r) => r.method === "POST")?.body).toEqual({ tables: [SALES] }),
    );
  });

  it("marks a mapping a member edited by hand", async () => {
    const edited = mapping(CUSTOMER, "dim_customer", {
      columns: [col(COL_EMAIL, "email", "direct", 2, "c.email", { edited: true })],
    });
    renderApp(backend({ role: "editor", tableMapping: () => json(edited) }), core());

    const region = await screen.findByRole("region", { name: "Mappings of dim_customer" });
    expect(await within(region).findByTitle("Edited by hand")).toHaveTextContent("edited");
  });

  it("shows a running draft with its progress and start time", async () => {
    renderApp(
      backend({
        role: "editor",
        draftJob: draftJob({ status: "running", done: 1, finished_at: null }),
      }),
      core(),
    );

    const strip = await screen.findByRole("status");
    expect(strip).toHaveTextContent(/Drafting the Core mappings… 1 of 3 tables · started \d/);
    expect(strip).toHaveTextContent("Nothing changes until you accept a suggestion.");
    expect(strip).not.toHaveTextContent("started by");
  });

  it("shows a table fed by two branches without a rule as having none yet", async () => {
    const twoBranches = mapping(CUSTOMER, "dim_customer", {
      integration_rule: null,
      match_keys: [],
      branches: SALES_MAPPING.branches,
    });
    renderApp(backend({ tableMapping: () => json(twoBranches) }), core());

    const region = await screen.findByRole("region", { name: "Mappings of dim_customer" });
    expect(await within(region).findByText("None yet")).toBeInTheDocument();
    expect(within(region).getByText("Match keys").nextElementSibling).toHaveTextContent("None");
  });

  it("sets off the clause keywords of a suggested branch's SQL", async () => {
    renderApp(backend({ role: "editor", suggestions: SUGGESTIONS }), core("&tab=suggested"));
    const table = await screen.findByRole("table", { name: "Suggested mappings" });
    const branch = within(table)
      .getAllByRole("row")
      .find((r) => r.textContent?.includes("New branch"))!;

    fireEvent.click(branch);

    const from = await screen.findByText("FROM", { selector: "strong" });
    expect(from).toHaveClass("text-primary");
  });
});

const CHANGE = "e0000000-0000-4000-8000-000000000003";
const STALE = "e0000000-0000-4000-8000-000000000004";
const MAPPED = {
  mapping_type: "direct",
  rule_text: "",
  sql_expression: "c.email",
  lookup: null,
};

describe("the Mappings Suggested tab after a run with skips", () => {
  it("lists Skipped (N) collapsed at the top, and dismisses it for everyone", async () => {
    const requests = renderApp(
      backend({
        role: "editor",
        suggestions: SUGGESTIONS,
        skipped: [
          {
            action: "branch",
            target: "core.dim_customer: Web",
            reason: "city: stg_web.no_column is not a column.",
            created_at: "2026-01-05T09:02:00Z",
          },
        ],
      }),
      core("&tab=suggested"),
    );

    const section = await screen.findByRole("region", { name: "Skipped" });
    const toggle = within(section).getByRole("button", { name: /Skipped \(1\)/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(within(section).queryByText("core.dim_customer: Web")).not.toBeInTheDocument();
    fireEvent.click(toggle);
    expect(within(section).getByText("core.dim_customer: Web")).toBeInTheDocument();
    expect(within(section).queryByRole("button", { name: /Accept/ })).not.toBeInTheDocument();

    fireEvent.click(within(section).getByRole("button", { name: "Dismiss skipped" }));

    await waitFor(() =>
      expect(screen.queryByRole("region", { name: "Skipped" })).not.toBeInTheDocument(),
    );
    expect(
      requests.some(
        (r) => r.path === `${DW}/skipped-actions/dismiss` && r.query.source === "mapping",
      ),
    ).toBe(true);
  });

  it("marks a change over a member's edit with ⚠ and has no Conflict type or filter", async () => {
    renderApp(
      backend({
        role: "editor",
        suggestions: [
          suggestion(CHANGE, "change", {
            branch_name: "Shop",
            column_name: "email",
            mapping: { ...MAPPED, sql_expression: "LOWER(c.email)", mapping_type: "derived" },
            current: MAPPED,
            overwrites: "You edited the SQL expression after the last run",
          }),
        ],
      }),
      core("&tab=suggested"),
    );

    const table = await screen.findByRole("table", { name: "Suggested mappings" });
    const row = within(table)
      .getAllByRole("row")
      .find((r) => r.textContent?.includes("email"))!;
    expect(row).toHaveTextContent("Change");
    expect(screen.queryByRole("button", { name: /Conflicts/ })).not.toBeInTheDocument();
    const warning = within(row).getByRole("button", {
      name: "You edited the SQL expression after the last run. Accepting overwrites it.",
    });
    fireEvent.focus(warning);
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      "You edited the SQL expression after the last run",
    );
    expect(within(row).getByRole("button", { name: "Accept" })).not.toHaveAttribute(
      "aria-disabled",
    );
  });

  it("shows an Out of date row's reason with only Reject", async () => {
    renderApp(
      backend({
        role: "editor",
        suggestions: [
          suggestion(STALE, "mapping", {
            branch_name: "Shop",
            column_name: "email",
            mapping: MAPPED,
            out_of_date: "The branch Shop was removed since.",
          }),
        ],
      }),
      core("&tab=suggested"),
    );

    const table = await screen.findByRole("table", { name: "Suggested mappings" });
    const row = within(table)
      .getAllByRole("row")
      .find((r) => r.textContent?.includes("email"))!;
    expect(row).toHaveTextContent("Out of date");
    expect(row).toHaveTextContent("The branch Shop was removed since.");
    expect(within(row).queryByRole("button", { name: /Accept/ })).not.toBeInTheDocument();
    expect(within(row).getByRole("button", { name: "Reject" })).toBeInTheDocument();
  });

  it("shows the last run's outcome in the status bar", async () => {
    renderApp(
      backend({
        role: "editor",
        draftJob: draftJob({ outcome: "2 suggestions, 1 skipped.", skipped: 1 }),
      }),
      core(),
    );

    const strip = await screen.findByRole("status", { name: "Last run" });
    expect(strip).toHaveTextContent("2 suggestions, 1 skipped.");
    expect(strip).toHaveTextContent("See Skipped in Suggested.");
  });
});
