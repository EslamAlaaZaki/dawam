import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { openMenu } from "../test/menus";
import {
  json,
  renderApp,
  setCsrfCookie,
  type ApiRequest,
} from "../test/renderApp";

const WORKSPACE_ID = "11111111-1111-4111-8111-111111111111";
const API = `/api/v1/workspaces/${WORKSPACE_ID}`;
const PATH = `/workspaces/${WORKSPACE_ID}?folder=dw/staging/mappings`;
const SYSTEM_ID = "33333333-3333-4333-8333-333333333333";

const ADA = {
  id: "8d6f1c1e-1f43-4c1b-9b8f-5a1f2b3c4d5e",
  email: "ada@example.com",
  display_name: "Ada Lovelace",
  system_role: "user",
  must_change_password: false,
};

const WORKSPACE = {
  id: WORKSPACE_ID,
  name: "Retail DW",
  description: "",
  domain: "",
  role: "viewer",
  permissions: ["workspace.view"],
  status: "active",
  archived_at: null,
  version: 1,
  created_at: "2026-01-05T09:00:00Z",
  updated_at: "2026-01-05T09:00:00Z",
};

let n = 0;
function column(
  name: string,
  mapping_type: "direct" | "hashed" | "system",
  extra: Record<string, unknown> = {},
) {
  n += 1;
  return {
    column_id: `b0000000-0000-4000-8000-${String(n).padStart(12, "0")}`,
    column_name: name,
    data_type: { type: "string", length: 40 },
    is_system: mapping_type === "system",
    role: mapping_type === "system" ? "audit" : "attribute",
    review_flags: [],
    mapping_type,
    source_column_name: mapping_type === "system" ? null : name,
    source_data_type: mapping_type === "system" ? null : "varchar(40)",
    source_type:
      mapping_type === "system" ? null : { type: "string", length: 40 },
    is_pii: mapping_type === "hashed",
    mapping_version: mapping_type === "system" ? null : 1,
    is_nullable: true,
    version: 1,
    edited_fields: [],
    naming_violations: [],
    ...extra,
  };
}

const MAPPINGS = {
  tables: [
    {
      table_id: "a0000000-0000-4000-8000-000000000001",
      table_name: "stg_cbs_customers",
      review_flags: [],
      system_id: SYSTEM_ID,
      system_name: "Core Banking",
      system_code: "cbs",
      source_db_schema: "dbo",
      source_table_name: "customers",
      version: 3,
      edited_fields: [],
      naming_violations: [],
      columns: [
        column("customer_id", "direct"),
        column("email", "hashed"),
        column("full_name", "direct", {
          review_flags: [{ code: "truncated", message: "cut" }],
          // Accepted PII left direct: shown as not hashed.
          is_pii: true,
        }),
        column("_loaded_at", "system"),
      ],
    },
    {
      table_id: "a0000000-0000-4000-8000-000000000002",
      table_name: "stg_cbs_accounts",
      review_flags: [],
      system_id: SYSTEM_ID,
      system_name: "Core Banking",
      system_code: "cbs",
      source_db_schema: "dbo",
      source_table_name: "accounts",
      version: 1,
      edited_fields: [],
      naming_violations: [],
      columns: [column("account_id", "direct"), column("_loaded_at", "system")],
    },
  ],
  totals: {
    tables: 2,
    columns: 6,
    direct: 3,
    hashed: 1,
    audit: 2,
    to_review: 1,
    pii: 2,
    identifier_limit: 63,
  },
};

function backend(
  mappings: object,
  role: "viewer" | "editor" = "viewer",
  changes: object[] = [],
  reached: object[] = [],
) {
  return (r: ApiRequest) => {
    if (r.method === "POST" && r.path.endsWith("/edit-impact")) {
      return json({ items: reached });
    }
    if (r.method === "PATCH" || r.path.endsWith("/staging/generate")) {
      return json({
        tables_created: 1,
        columns_created: 9,
        tables_existing: 11,
        flags: [],
      });
    }
    if (
      r.method === "PUT" &&
      r.path.startsWith(`${API}/data-warehouse/staging/columns/`)
    ) {
      return json({});
    }
    switch (`${r.method} ${r.path}`) {
      case "GET /api/v1/me":
        return json(ADA);
      case `GET ${API}`:
        return json(
          role === "viewer"
            ? WORKSPACE
            : {
                ...WORKSPACE,
                role,
                permissions: ["dw_schema.edit", "workspace.view"],
              },
        );
      case `GET ${API}/progress`:
        return json({
          source_analysis: [],
          kpis: { status: "not_started" },
          dw_modeling: [],
        });
      case `GET ${API}/members`:
        return json({ items: [] });
      case `GET ${API}/data-warehouse`:
        return json({
          set_up: true,
          target_platform: "postgresql",
          version: 1,
        });
      case `GET ${API}/systems`:
        return json({ items: [], next_cursor: null });
      case `GET ${API}/data-warehouse/staging/mappings`:
        return json(mappings);
      case `GET ${API}/data-warehouse/staging/source-changes`:
        return json({ items: changes });
    }
    return undefined;
  };
}

let clearCookie: () => void;
beforeEach(() => {
  n = 0;
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

describe("the Staging Mappings page", () => {
  it("shows the summary cards from the totals", async () => {
    renderApp(backend(MAPPINGS), PATH);

    expect(
      await screen.findByRole("heading", { name: /Staging mappings/ }),
    ).toBeInTheDocument();
    expect(screen.getByText("Fully mapped")).toBeInTheDocument();
    expect(screen.getByText("100%")).toBeInTheDocument();
    expect(screen.getByText("6 / 6 columns")).toBeInTheDocument();
    const card = (label: string) => screen.getByRole("group", { name: label });
    expect(within(card("Copied direct")).getByText("3")).toBeInTheDocument();
    expect(within(card("Hashed (PII)")).getByText("1")).toBeInTheDocument();
    expect(within(card("To review")).getByText("1")).toBeInTheDocument();
  });

  it("groups the tree by Source System and marks each table's state", async () => {
    renderApp(backend(MAPPINGS), PATH);

    const tree = await screen.findByRole("list", {
      name: "Staging tables by Source System",
    });
    const group = within(tree).getByRole("button", { name: /^Core Banking/ });
    expect(group).toHaveAttribute("aria-expanded", "true");
    expect(group).toHaveTextContent("2");
    const row = (name: string) =>
      within(tree).getByRole("button", { name }).closest("li")!;
    expect(
      within(row("stg_cbs_customers")).getByRole("img", { name: "To review" }),
    ).toBeInTheDocument();
    expect(
      within(row("stg_cbs_accounts")).getByRole("img", {
        name: "Copied direct",
      }),
    ).toBeInTheDocument();
    expect(
      within(screen.getByRole("list", { name: "Legend" })).getByText(
        "Has hashed",
      ),
    ).toBeInTheDocument();
    // No filter, so no per-table column count.
    expect(row("stg_cbs_customers")).not.toHaveTextContent("4");

    fireEvent.click(group);
    expect(
      within(tree).queryByRole("button", { name: "stg_cbs_customers" }),
    ).not.toBeInTheDocument();
  });

  it("badges the selected table and its columns, and marks PII", async () => {
    renderApp(backend(MAPPINGS), PATH);

    const region = await screen.findByRole("region", {
      name: "Mappings of stg_cbs_customers",
    });
    expect(
      within(region).getByRole("heading", { name: "stg_cbs_customers" }),
    ).toBeInTheDocument();
    expect(within(region).getByText("1 hashed")).toBeInTheDocument();
    expect(within(region).getByText("1 to review")).toBeInTheDocument();
    expect(within(region).getByText("Core Banking")).toBeInTheDocument();
    expect(within(region).getByText(/4 columns/)).toBeInTheDocument();
    expect(within(region).getByText("dbo.customers")).toBeInTheDocument();
    expect(within(region).getByText("Truncated")).toBeInTheDocument();
    expect(
      within(region).getAllByText("Audit", {
        selector: "span.bg-transparent",
      })[0],
    ).toBeInTheDocument();
    expect(within(region).getAllByText("none").length).toBeGreaterThan(0);

    // email (hashed) and full_name (direct) are accepted PII; a viewer only sees the state.
    expect(
      within(region).getAllByRole("img", { name: "Accepted PII" }),
    ).toHaveLength(2);
    expect(within(region).getByText("PII not hashed")).toBeInTheDocument();
    expect(within(region).getByText("Hashed")).toBeInTheDocument();
    expect(within(region).queryByRole("radiogroup")).not.toBeInTheDocument();
    expect(
      within(region).queryByRole("link", { name: "Change in PII" }),
    ).not.toBeInTheDocument();
    expect(screen.getByText(/of 2 PII columns/)).toBeInTheDocument();
  });

  it("lets an editor switch a PII column between hashed and direct", async () => {
    const requests = renderApp(backend(MAPPINGS, "editor"), PATH);

    const region = await screen.findByRole("region", {
      name: "Mappings of stg_cbs_customers",
    });
    const email = within(region).getByRole("radiogroup", {
      name: "Mapping of email",
    });
    expect(
      within(email).getByRole("radio", { name: "Hashed" }),
    ).toHaveAttribute("aria-checked", "true");
    // Only PII columns can be switched.
    expect(
      within(region).queryByRole("radiogroup", {
        name: "Mapping of customer_id",
      }),
    ).not.toBeInTheDocument();

    fireEvent.click(within(email).getByRole("radio", { name: "Direct" }));

    await waitFor(() =>
      expect(requests.some((r) => r.method === "PUT")).toBe(true),
    );
    const put = requests.find((r) => r.method === "PUT")!;
    expect(put.path).toBe(
      `${API}/data-warehouse/staging/columns/${MAPPINGS.tables[0]!.columns[1]!.column_id}/mapping`,
    );
    expect(put.body).toEqual({ mapping_type: "direct", version: 1 });
  });

  it("shows the clicked table's columns", async () => {
    renderApp(backend(MAPPINGS), PATH);
    await screen.findByRole("region", {
      name: "Mappings of stg_cbs_customers",
    });

    fireEvent.click(screen.getByRole("button", { name: "stg_cbs_accounts" }));
    const region = screen.getByRole("region", {
      name: "Mappings of stg_cbs_accounts",
    });
    expect(within(region).getAllByText("account_id").length).toBeGreaterThan(0);
    expect(screen.queryByText("customer_id")).not.toBeInTheDocument();
  });

  it("narrows the tree by segment, counts matches and falls back to the first visible table", async () => {
    renderApp(backend(MAPPINGS), PATH);
    await screen.findByRole("region", {
      name: "Mappings of stg_cbs_customers",
    });

    expect(
      screen.getByRole("button", { name: /^Hasheds*1$/ }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /^To reviews*1$/ }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /^Audits*2$/ }),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "stg_cbs_accounts" }));
    fireEvent.click(screen.getByRole("button", { name: /^Hashed/ }));
    const tree = screen.getByRole("list", {
      name: "Staging tables by Source System",
    });
    expect(
      within(tree).queryByRole("button", { name: "stg_cbs_accounts" }),
    ).not.toBeInTheDocument();
    // The chosen table is filtered out, so the first visible one shows.
    const region = screen.getByRole("region", {
      name: "Mappings of stg_cbs_customers",
    });
    expect(within(region).getAllByText("email").length).toBeGreaterThan(0);
    expect(within(region).queryByText("customer_id")).not.toBeInTheDocument();
    expect(
      within(
        within(tree)
          .getByRole("button", { name: "stg_cbs_customers" })
          .closest("li")!,
      ).getByText("1"),
    ).toBeInTheDocument();

    // No column left: the right side says so.
    fireEvent.change(screen.getByLabelText("Search by name"), {
      target: { value: "nothing_here" },
    });
    expect(screen.getByText("No table matches.")).toBeInTheDocument();
    expect(
      screen.getByText("No column matches this filter."),
    ).toBeInTheDocument();

    // With the filter back on All, only the search misses.
    fireEvent.click(screen.getByRole("button", { name: /^All/ }));
    expect(screen.getByText("No table or column matches.")).toBeInTheDocument();
  });

  it("searches by table or column name in the tree, with no separate text filter", async () => {
    renderApp(backend(MAPPINGS), PATH);
    await screen.findByRole("region", {
      name: "Mappings of stg_cbs_customers",
    });

    expect(
      screen.queryByLabelText("Filter by table or column"),
    ).not.toBeInTheDocument();
    const search = screen.getByRole("searchbox", { name: "Search by name" });
    expect(search).toHaveAttribute("placeholder", "A table or column");

    fireEvent.change(search, { target: { value: "account" } });
    const tree = screen.getByRole("list", {
      name: "Staging tables by Source System",
    });
    expect(
      within(tree).queryByRole("button", { name: "stg_cbs_customers" }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("region", { name: "Mappings of stg_cbs_accounts" }),
    ).toBeInTheDocument();

    // A column name finds its table; only matching columns show.
    fireEvent.change(search, { target: { value: "full_name" } });
    const region = screen.getByRole("region", {
      name: "Mappings of stg_cbs_customers",
    });
    expect(within(region).getAllByText("full_name").length).toBeGreaterThan(0);
    expect(within(region).queryByText("customer_id")).not.toBeInTheDocument();
  });

  it("offers XLSX and CSV downloads of the staging mapping sheet", async () => {
    renderApp(backend(MAPPINGS), PATH);

    const button = await screen.findByRole("button", {
      name: /Export mapping sheet/,
    });
    openMenu(button);
    const xlsx = await screen.findByRole("menuitem", { name: /Download XLSX/ });
    expect(xlsx.getAttribute("href")).toBe(
      `${API}/data-warehouse/mapping-sheet?layer=staging&format=xlsx`,
    );
    expect(
      screen
        .getByRole("menuitem", { name: /Download CSV/ })
        .getAttribute("href"),
    ).toBe(`${API}/data-warehouse/mapping-sheet?layer=staging&format=csv`);
  });

  it("explains an empty Layer, with the Generate button in it for an editor", async () => {
    const empty = {
      tables: [],
      totals: {
        tables: 0,
        columns: 0,
        direct: 0,
        hashed: 0,
        audit: 0,
        to_review: 0,
        pii: 0,
        identifier_limit: 63,
      },
    };
    const requests = renderApp(backend(empty, "editor"), PATH);

    expect(
      await screen.findByText("No Staging Tables yet"),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Open Model/ }),
    ).not.toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "Generate Staging Layer" }),
    );

    await waitFor(() =>
      expect(requests.some((r) => r.method === "POST")).toBe(true),
    );
    expect(
      await screen.findByRole("status", { name: "Generation result" }),
    ).toHaveTextContent("1 Staging Table and 9 columns created.");
    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(
      screen.queryByRole("status", { name: "Generation result" }),
    ).not.toBeInTheDocument();
  });

  it("hides Generate and the edit buttons from a viewer", async () => {
    renderApp(backend(MAPPINGS), PATH);

    await screen.findByRole("region", {
      name: "Mappings of stg_cbs_customers",
    });
    expect(
      screen.queryByRole("button", { name: "Generate Staging Layer" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Edit customer_id" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Rename stg_cbs_customers" }),
    ).not.toBeInTheDocument();
  });

  it("shows the facts line, nullability, edits and naming issues", async () => {
    const naming = [
      { code: "case_style", message: "m", expected: "lower" },
      { code: "length", message: "m", expected: "63" },
    ];
    const mappings = structuredClone(MAPPINGS);
    mappings.tables[0]!.naming_violations = [
      { code: "prefix", message: "m", expected: "stg_" },
    ] as never;
    mappings.tables[0]!.columns[0] = {
      ...mappings.tables[0]!.columns[0]!,
      is_nullable: false,
      edited_fields: ["name"],
      naming_violations: naming,
    } as never;
    renderApp(backend(mappings), PATH);

    const region = await screen.findByRole("region", {
      name: "Mappings of stg_cbs_customers",
    });
    expect(screen.queryByText(/1 Source System · PostgreSQL/)).toBeNull();
    expect(within(region).getByText("string(40) not null")).toBeInTheDocument();
    expect(within(region).getByText("Edited")).toBeInTheDocument();
    expect(within(region).getByText("No stg_ prefix")).toBeInTheDocument();
    expect(within(region).getByText("Not lower case")).toBeInTheDocument();
    expect(within(region).getByText("Over 63 bytes")).toBeInTheDocument();
    // customer_id (two naming issues) and full_name (truncated) are the columns to review.
    expect(within(region).getByText("2 to review")).toBeInTheDocument();
  });

  it("edits a column: sends only what changed, with the version", async () => {
    const mappings = structuredClone(MAPPINGS);
    mappings.tables[0]!.columns[0] = {
      ...mappings.tables[0]!.columns[0]!,
      column_name: "CustomerID",
      version: 4,
      review_flags: [{ code: "placeholder", message: "Not Latin." }] as never,
    };
    const requests = renderApp(backend(mappings, "editor"), PATH);

    fireEvent.click(
      await screen.findByRole("button", { name: "Edit CustomerID" }),
    );
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Edit column")).toBeInTheDocument();
    expect(
      within(dialog).getByText("stg_cbs_customers.CustomerID"),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByText("dbo.customers.customer_id"),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByText(
        /Change the name below, or keep the generated one\./,
      ),
    ).toBeInTheDocument();

    fireEvent.change(within(dialog).getByLabelText("Name"), {
      target: { value: "customer_id" },
    });
    fireEvent.click(within(dialog).getByRole("checkbox", { name: "Nullable" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(requests.some((r) => r.method === "PATCH")).toBe(true),
    );
    const patch = requests.find((r) => r.method === "PATCH")!;
    expect(patch.path).toBe(
      `${API}/data-warehouse/tables/${MAPPINGS.tables[0]!.table_id}/columns/${mappings.tables[0]!.columns[0]!.column_id}`,
    );
    expect(patch.body).toEqual({
      version: 4,
      name: "customer_id",
      is_nullable: false,
    });
  });

  it("warns, without blocking Save, when the chosen type cannot hold the source", async () => {
    const mappings = structuredClone(MAPPINGS);
    mappings.tables[0]!.columns[0] = {
      ...mappings.tables[0]!.columns[0]!,
      column_name: "CustomerID",
    };
    renderApp(backend(mappings, "editor"), PATH);

    fireEvent.click(
      await screen.findByRole("button", { name: "Edit CustomerID" }),
    );
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).queryByRole("alert")).not.toBeInTheDocument();

    fireEvent.change(within(dialog).getByLabelText("Length"), {
      target: { value: "10" },
    });
    expect(within(dialog).getByRole("alert")).toHaveTextContent(
      "varchar(10) is shorter than the source's varchar(40).",
    );

    fireEvent.change(within(dialog).getByLabelText("Data type"), {
      target: { value: "integer" },
    });
    expect(within(dialog).getByRole("alert")).toHaveTextContent(
      "integer can't hold varchar values from the source; the load would fail.",
    );
    expect(within(dialog).getByRole("button", { name: "Save" })).toBeEnabled();
  });

  it("fixes the type of a hashed column: the type control is disabled", async () => {
    renderApp(backend(MAPPINGS, "editor"), PATH);

    fireEvent.click(await screen.findByRole("button", { name: "Edit email" }));

    const dialog = await screen.findByRole("dialog");
    expect(
      within(dialog).getByText("Hashed · type fixed at char(64)"),
    ).toBeInTheDocument();
    expect(within(dialog).getByLabelText("Data type")).toBeDisabled();
  });

  it("has no edit button on an audit column", async () => {
    renderApp(backend(MAPPINGS, "editor"), PATH);

    await screen.findByRole("button", { name: "Edit email" });
    expect(
      screen.queryByRole("button", { name: "Edit _loaded_at" }),
    ).not.toBeInTheDocument();
  });

  it("renames a table with its version", async () => {
    const requests = renderApp(backend(MAPPINGS, "editor"), PATH);

    fireEvent.click(
      await screen.findByRole("button", { name: "Rename stg_cbs_customers" }),
    );
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Rename table")).toBeInTheDocument();
    expect(within(dialog).getByText("dbo.customers")).toBeInTheDocument();
    expect(
      within(dialog).getByText("Starts with stg_, lower case, up to 63 bytes."),
    ).toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText("Name"), {
      target: { value: "stg_cbs_clients" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(requests.some((r) => r.method === "PATCH")).toBe(true),
    );
    expect(requests.find((r) => r.method === "PATCH")!.body).toEqual({
      version: 3,
      name: "stg_cbs_clients",
    });
  });

  it("confirms a rename that reaches downstream, and saves only on Save change", async () => {
    const reached = [
      {
        layer: "core",
        action: "rewrite",
        object_type: "dw_table",
        object_id: "t-core",
        label: "core.dim_customer",
        reason: "it reads the table; its mapping now reads the new name",
        values: null,
      },
    ];
    const requests = renderApp(backend(MAPPINGS, "editor", [], reached), PATH);

    fireEvent.click(
      await screen.findByRole("button", { name: "Rename stg_cbs_customers" }),
    );
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Name"), {
      target: { value: "stg_cbs_clients" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    const confirm = await screen.findByRole("dialog", {
      name: "Save this change?",
    });
    expect(
      within(confirm).getByLabelText("What the edit changes"),
    ).toHaveTextContent("core.dim_customer");
    expect(requests.find((r) => r.path.endsWith("/edit-impact"))!.body).toEqual(
      { name: "stg_cbs_clients" },
    );
    expect(requests.some((r) => r.method === "PATCH")).toBe(false);

    fireEvent.click(
      within(confirm).getByRole("button", { name: "Save change" }),
    );
    await waitFor(() =>
      expect(requests.some((r) => r.method === "PATCH")).toBe(true),
    );
  });

  it("confirms a column edit that reaches downstream; Cancel saves nothing", async () => {
    const reached = [
      {
        layer: "core",
        action: "needs_review",
        object_type: "dw_column",
        object_id: "c-core",
        label: "core.dim_customer.name_upper",
        reason:
          "Kept as it is. Its mapping reads `name`: check it still works.",
        values: null,
      },
    ];
    const requests = renderApp(backend(MAPPINGS, "editor", [], reached), PATH);
    const first = MAPPINGS.tables[0]!.columns[0]!;

    fireEvent.click(
      await screen.findByRole("button", { name: `Edit ${first.column_name}` }),
    );
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("checkbox", { name: "Nullable" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    const confirm = await screen.findByRole("dialog", {
      name: "Save this change?",
    });
    expect(
      within(confirm).getByLabelText("What the edit changes"),
    ).toHaveTextContent("Needs reviewcore.dim_customer.name_upper");
    fireEvent.click(within(confirm).getByRole("button", { name: "Cancel" }));

    await waitFor(() =>
      expect(
        screen.queryByRole("dialog", { name: "Save this change?" }),
      ).toBeNull(),
    );
    expect(requests.some((r) => r.method === "PATCH")).toBe(false);
  });

  it("opens the Mappings page for an old Staging Model link", async () => {
    renderApp(
      backend(MAPPINGS),
      `/workspaces/${WORKSPACE_ID}?folder=dw/staging/model`,
    );

    expect(
      await screen.findByRole("heading", { name: /Staging mappings/ }),
    ).toBeInTheDocument();
  });

  it("keeps a flag as generated: the ticked codes are saved without a change", async () => {
    const mappings = structuredClone(MAPPINGS);
    mappings.tables[0]!.columns[2] = {
      ...mappings.tables[0]!.columns[2]!,
      version: 5,
      review_flags: [
        { code: "truncated", message: "cut" },
        { code: "lossy_type", message: "money became numeric(19,4)." },
      ] as never,
    };
    const requests = renderApp(backend(mappings, "editor"), PATH);

    fireEvent.click(
      await screen.findByRole("button", { name: "Edit full_name" }),
    );
    const dialog = await screen.findByRole("dialog");
    expect(
      within(dialog).getByText(
        /Change the type below, or keep the generated one\./,
      ),
    ).toBeInTheDocument();
    const ticks = within(dialog).getAllByRole("checkbox", {
      name: "Keep as generated: I checked it",
    });
    expect(ticks).toHaveLength(2);
    fireEvent.click(ticks[1]!);
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(requests.some((r) => r.method === "PATCH")).toBe(true),
    );
    expect(requests.find((r) => r.method === "PATCH")!.body).toEqual({
      version: 5,
      keep_flags: ["lossy_type"],
    });
  });

  it("says a hashed column keeps its type at char(64), and still lets the flag be kept", async () => {
    const mappings = structuredClone(MAPPINGS);
    mappings.tables[0]!.columns[1] = {
      ...mappings.tables[0]!.columns[1]!,
      review_flags: [{ code: "lossy_type", message: "Lossy." }] as never,
    };
    const requests = renderApp(backend(mappings, "editor"), PATH);

    fireEvent.click(await screen.findByRole("button", { name: "Edit email" }));
    const dialog = await screen.findByRole("dialog");
    expect(
      within(dialog).getByText(
        /The column is hashed, so its type stays char\(64\)\./,
      ),
    ).toBeInTheDocument();
    fireEvent.click(
      within(dialog).getByRole("checkbox", {
        name: "Keep as generated: I checked it",
      }),
    );
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(requests.some((r) => r.method === "PATCH")).toBe(true),
    );
    expect(requests.find((r) => r.method === "PATCH")!.body).toMatchObject({
      keep_flags: ["lossy_type"],
    });
  });

  it("counts a reviewed flag as resolved and badges the column Kept as generated", async () => {
    const mappings = structuredClone(MAPPINGS);
    mappings.tables[0]!.columns[2] = {
      ...mappings.tables[0]!.columns[2]!,
      review_flags: [
        {
          code: "truncated",
          message: "cut",
          reviewed_by: "8d6f1c1e-1f43-4c1b-9b8f-5a1f2b3c4d5e",
          reviewed_at: "2026-01-05T09:00:00Z",
        },
      ] as never,
    };
    renderApp(backend(mappings, "editor"), PATH);

    const region = await screen.findByRole("region", {
      name: "Mappings of stg_cbs_customers",
    });
    expect(within(region).getByText("Kept as generated")).toBeInTheDocument();
    // Nothing is left to review in the table.
    expect(within(region).queryByText("1 to review")).not.toBeInTheDocument();
    expect(within(region).queryByText("Truncated")).not.toBeInTheDocument();
  });

  it("opens the Edit dialog of the column a link names", async () => {
    const column = MAPPINGS.tables[0]!.columns[0]!;
    renderApp(
      backend(MAPPINGS, "editor"),
      `${PATH}&table=${MAPPINGS.tables[0]!.table_id}&column=${column.column_id}`,
    );

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Edit column")).toBeInTheDocument();
    expect(
      within(dialog).getByText("stg_cbs_customers.customer_id"),
    ).toBeInTheDocument();
  });

  it("opens the Rename dialog of the table a link names", async () => {
    renderApp(
      backend(MAPPINGS, "editor"),
      `${PATH}&table=${MAPPINGS.tables[1]!.table_id}&rename=1`,
    );

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Rename table")).toBeInTheDocument();
    expect(within(dialog).getByLabelText("Name")).toHaveValue(
      "stg_cbs_accounts",
    );
  });

  it("does not open a dialog for a viewer who follows such a link", async () => {
    renderApp(
      backend(MAPPINGS),
      `${PATH}&table=${MAPPINGS.tables[0]!.table_id}&column=${MAPPINGS.tables[0]!.columns[0]!.column_id}`,
    );

    await screen.findByRole("region", {
      name: "Mappings of stg_cbs_customers",
    });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});

describe("the Source changes tab", () => {
  const change = (id: string, kind: string, label: string, extra = {}) => ({
    id: `c0000000-0000-4000-8000-00000000000${id}`,
    source_system_id: SYSTEM_ID,
    system_name: "Core Banking",
    system_code: "cbs",
    snapshot_id: "d0000000-0000-4000-8000-000000000001",
    snapshot_taken_at: "2026-03-02T09:30:00Z",
    kind,
    object_label: label,
    before: null,
    after: null,
    source_table_id: "e0000000-0000-4000-8000-000000000001",
    source_schema: "public",
    source_column_id: null,
    dw_table_id: "a0000000-0000-4000-8000-000000000001",
    dw_column_id: null,
    reaches: { core: 0, mart: 0, kpi: 0 },
    ...extra,
  });
  const REMOVED = change("1", "removed_column", "stg_cbs_customers.full_name", {
    before: "string(40) null",
    reaches: { core: 1, mart: 2, kpi: 1 },
  });
  const ADDED = change("2", "new_column", "stg_cbs_customers.name", {
    after: "string(80) null",
  });
  const RETYPED = change("3", "retyped", "stg_cbs_accounts.account_id", {
    before: "string(40)",
    after: "string(80)",
  });
  const item = (layer: string, action: string, label: string, reason = "") => ({
    layer,
    action,
    object_type: layer === "kpi" ? "kpi" : "dw_column",
    object_id: `${layer}:${label}`,
    label,
    reason,
  });
  const IMPACT: Record<string, object[]> = {
    [REMOVED.id]: [
      item("staging", "delete", "stg_cbs_customers.full_name"),
      item(
        "core",
        "delete",
        "core.dim_customer.full_name",
        "direct copy: deleted",
      ),
      item(
        "mart",
        "delete",
        "mart.dim_customer_m.full_name",
        "direct copy: deleted",
      ),
      item(
        "mart",
        "unmap",
        "mart.dim_customer_m.initials",
        "its expression reads it",
      ),
      item("kpi", "not_linked", "Customers", "links and formula removed"),
    ],
    [ADDED.id]: [item("staging", "add", "stg_cbs_customers.name")],
    [RETYPED.id]: [
      item("staging", "retype", "stg_cbs_accounts.account_id", "string(80)"),
    ],
  };
  const api = (
    role: "viewer" | "editor",
    changes = [REMOVED, ADDED, RETYPED],
  ) => {
    const inner = backend(MAPPINGS, role, changes);
    return (r: ApiRequest) => {
      if (r.path === `${API}/data-warehouse/staging/source-changes/impact`) {
        const ids = (r.body as { change_ids: string[] }).change_ids;
        return json({ items: ids.flatMap((id) => IMPACT[id] ?? []) });
      }
      if (r.method === "POST" && r.path.endsWith("/source-changes/accept")) {
        return json({
          decided: (r.body as { change_ids: string[] }).change_ids.length,
        });
      }
      if (r.method === "POST" && r.path.endsWith("/source-changes/reject")) {
        return json({
          decided: (r.body as { change_ids: string[] }).change_ids.length,
        });
      }
      if (r.method === "POST" && r.path.endsWith("/rename")) {
        return new Response(null, { status: 204 });
      }
      return inner(r);
    };
  };
  const SOURCE = `${PATH}&tab=source-changes`;
  const rowOf = async (label: string) =>
    (await screen.findByText(label)).closest("tr") as HTMLElement;

  it("lists each change by Source System with what it reaches, and opens the impact", async () => {
    renderApp(api("viewer"), SOURCE);

    expect(
      await screen.findByRole("tab", { name: /Source changess*3/ }),
    ).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText("3 changes")).toBeInTheDocument();
    const removed = await rowOf("stg_cbs_customers.full_name");
    expect(within(removed).getByText("Removed column")).toBeInTheDocument();
    expect(within(removed).getByText("string(40) null")).toBeInTheDocument();
    const reaches = await within(removed).findByRole("button", {
      name: "1 Core · 2 Mart · 1 KPI",
    });
    expect(
      within(await rowOf("stg_cbs_customers.name")).getByText("New column"),
    ).toBeInTheDocument();
    expect(
      await within(await rowOf("stg_cbs_accounts.account_id")).findByRole(
        "button",
        {
          name: "Staging only",
        },
      ),
    ).toBeInTheDocument();
    // A viewer reads the rows but cannot decide them.
    expect(
      screen.queryByRole("button", { name: "Accept" }),
    ).not.toBeInTheDocument();

    fireEvent.click(reaches);

    expect(reaches).toHaveAttribute("aria-expanded", "true");
    expect(
      screen.getByText("Accept will do all of this at once"),
    ).toBeInTheDocument();
    const list = await screen.findByLabelText("What accepting it does");
    expect(
      within(list).getByText("core.dim_customer.full_name"),
    ).toBeInTheDocument();
    expect(within(list).getByText("Not linked")).toBeInTheDocument();
  });

  it("accepts an addition at once and says what changed", async () => {
    const requests = renderApp(api("editor"), SOURCE);

    fireEvent.click(
      within(await rowOf("stg_cbs_customers.name")).getByRole("button", {
        name: "Accept",
      }),
    );

    expect(await screen.findByText("Accepted 1 change")).toBeInTheDocument();
    expect(
      screen.getByText(/Staging, Core, Mart and KPIs updated as shown/),
    ).toBeInTheDocument();
    expect(
      requests.find((r) => r.path.endsWith("/source-changes/accept"))!.body,
    ).toEqual({ change_ids: [ADDED.id] });
  });

  it("confirms a removal with its impact before it deletes", async () => {
    const requests = renderApp(api("editor"), SOURCE);

    fireEvent.click(
      within(await rowOf("stg_cbs_customers.full_name")).getByRole("button", {
        name: "Accept",
      }),
    );

    const confirm = await screen.findByRole("alertdialog");
    expect(confirm).toHaveTextContent(
      "Accept removal of stg_cbs_customers.full_name?",
    );
    expect(confirm).toHaveTextContent(
      "Accepting deletes these from the Data Warehouse and unlinks what read them.",
    );
    expect(
      await within(confirm).findByText("mart.dim_customer_m.initials"),
    ).toBeInTheDocument();
    expect(confirm).toHaveTextContent(
      /If stg_cbs_customers.full_name was renamed rather than removed/,
    );
    expect(requests.some((r) => r.path.endsWith("/accept"))).toBe(false);

    fireEvent.click(
      within(confirm).getByRole("button", { name: "Accept and delete" }),
    );

    expect(await screen.findByText("Accepted 1 change")).toBeInTheDocument();
    expect(
      requests.find((r) => r.path.endsWith("/source-changes/accept"))!.body,
    ).toEqual({ change_ids: [REMOVED.id] });
  });

  it("marks a removed column as renamed to a new column of the same table", async () => {
    const requests = renderApp(api("editor"), SOURCE);
    const removed = await rowOf("stg_cbs_customers.full_name");
    expect(removed).toHaveTextContent(
      "Possibly renamed: a new column appeared in the same table.",
    );

    fireEvent.click(
      within(removed).getByRole("button", { name: "Mark as rename" }),
    );

    const dialog = await screen.findByRole("dialog", {
      name: "Mark as rename",
    });
    const option = within(dialog).getByRole("radio");
    expect(option).toBeChecked();
    expect(dialog).toHaveTextContent("name");
    fireEvent.click(
      within(dialog).getByRole("button", { name: "Mark as rename" }),
    );

    expect(await screen.findByText("Marked as rename")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(
      "full_name → name. The rename is confirmed on the Core Banking Source schema.",
    );
    const sent = requests.find((r) => r.path.endsWith("/rename"))!;
    expect(sent.path).toBe(
      `${API}/data-warehouse/staging/source-changes/${REMOVED.id}/rename`,
    );
    expect(sent.body).toEqual({ new_change_id: ADDED.id });
  });

  it("marks a removed table as renamed to a new table of the same schema", async () => {
    const GONE = change("4", "removed_table", "stg_cbs_public_clients", {
      before: "2 columns",
      reaches: { core: 2, mart: 1, kpi: 1 },
    });
    const NEW = change("5", "new_table", "stg_cbs_public_customers", {
      source_table_id: "e0000000-0000-4000-8000-000000000002",
      dw_table_id: null,
      after: "2 columns",
    });
    const OTHER = change("6", "new_table", "stg_cbs_sales_orders", {
      source_table_id: "e0000000-0000-4000-8000-000000000003",
      source_schema: "sales",
      dw_table_id: null,
      after: "3 columns",
    });
    const requests = renderApp(api("editor", [GONE, NEW, OTHER]), SOURCE);
    const removed = await rowOf("stg_cbs_public_clients");
    expect(removed).toHaveTextContent(
      "Possibly renamed: a new table appeared in the same schema.",
    );

    fireEvent.click(within(removed).getByRole("button", { name: "Accept" }));

    const confirm = await screen.findByRole("alertdialog");
    expect(confirm).toHaveTextContent(
      /A new table appeared in the same schema. If stg_cbs_public_clients was renamed rather than removed/,
    );
    fireEvent.click(
      within(confirm).getByRole("button", { name: "Mark as rename" }),
    );

    const dialog = await screen.findByRole("dialog", {
      name: "Mark as rename",
    });
    expect(dialog).toHaveTextContent("New tables in the same schema");
    // Only the new table of the same schema is offered.
    expect(within(dialog).getAllByRole("radio")).toHaveLength(1);
    expect(dialog).toHaveTextContent("stg_cbs_public_customers");
    expect(dialog).not.toHaveTextContent("stg_cbs_sales_orders");
    fireEvent.click(
      within(dialog).getByRole("button", { name: "Mark as rename" }),
    );

    expect(await screen.findByText("Marked as rename")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(
      "stg_cbs_public_clients → stg_cbs_public_customers.",
    );
    expect(requests.find((r) => r.path.endsWith("/rename"))!.body).toEqual({
      new_change_id: NEW.id,
    });
    expect(requests.some((r) => r.path.endsWith("/accept"))).toBe(false);
  });

  it("rejects the selected rows from the bulk bar", async () => {
    const requests = renderApp(api("editor"), SOURCE);
    for (const label of [
      "stg_cbs_customers.name",
      "stg_cbs_accounts.account_id",
    ]) {
      fireEvent.click(
        within(await rowOf(label)).getByRole("checkbox", {
          name: "Select this change",
        }),
      );
    }
    expect(screen.getByText("2 selected")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Reject selected" }));

    expect(await screen.findByText("Rejected 2 changes")).toBeInTheDocument();
    expect(
      screen.getByText(/Rejected additions come back with the next Snapshot/),
    ).toBeInTheDocument();
    expect(
      requests.find((r) => r.path.endsWith("/source-changes/reject"))!.body,
    ).toEqual({ change_ids: [ADDED.id, RETYPED.id] });

    // The result line closes from its own button.
    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByText("Rejected 2 changes")).toBeNull();
  });

  it("says when nothing waits", async () => {
    renderApp(api("editor", []), SOURCE);

    expect(
      await screen.findByText(
        "No source changes waiting. The next Snapshot lists what it changes here.",
      ),
    ).toBeInTheDocument();
  });

  it("asks for a row's impact only when it opens, in one request", async () => {
    const requests = renderApp(api("viewer"), SOURCE);
    const removed = await rowOf("stg_cbs_customers.full_name");
    expect(requests.some((r) => r.path.endsWith("/impact"))).toBe(false);

    fireEvent.click(
      within(removed).getByRole("button", { name: "1 Core · 2 Mart · 1 KPI" }),
    );

    expect(
      await screen.findByText("core.dim_customer.full_name"),
    ).toBeInTheDocument();
    const asked = requests.filter((r) => r.path.endsWith("/impact"));
    expect(asked.map((r) => [r.method, r.body])).toEqual([
      ["POST", { change_ids: [REMOVED.id] }],
    ]);
  });
});

describe("keeping a table flag as generated", () => {
  it("saves the ticked flag from the Rename dialog without a new name", async () => {
    const mappings = structuredClone(MAPPINGS);
    mappings.tables[0]!.review_flags = [
      { code: "placeholder", message: "Not Latin." },
    ] as never;
    const requests = renderApp(backend(mappings, "editor"), PATH);

    fireEvent.click(
      await screen.findByRole("button", { name: "Rename stg_cbs_customers" }),
    );
    const dialog = await screen.findByRole("dialog");
    expect(
      within(dialog).getByText(
        /Change the name below, or keep the generated one\./,
      ),
    ).toBeInTheDocument();
    const save = within(dialog).getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    fireEvent.click(
      within(dialog).getByRole("checkbox", {
        name: "Keep as generated: I checked it",
      }),
    );
    expect(save).toBeEnabled();
    fireEvent.click(save);

    await waitFor(() =>
      expect(requests.some((r) => r.method === "PATCH")).toBe(true),
    );
    expect(requests.find((r) => r.method === "PATCH")!.body).toEqual({
      version: 3,
      keep_flags: ["placeholder"],
    });
  });
});
