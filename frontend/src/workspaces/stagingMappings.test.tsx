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
  require_distinct_approver: false,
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
    status: "present",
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
      status: "present",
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
      status: "present",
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

function backend(mappings: object, role: "viewer" | "editor" = "viewer") {
  return (r: ApiRequest) => {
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
    expect(
      screen.getByText("2 tables · 6 columns · 1 Source System · PostgreSQL"),
    ).toBeInTheDocument();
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
    fireEvent.click(within(dialog).getByRole("checkbox", { name: "Not null" }));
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

describe("the Drop removed columns strip", () => {
  const CHANGE_SET = "cc000000-0000-4000-8000-000000000001";
  const removed = () => {
    const mappings = structuredClone(MAPPINGS);
    mappings.tables[0]!.columns[0] = {
      ...mappings.tables[0]!.columns[0]!,
      status: "source_removed",
    } as never;
    mappings.tables[1]!.columns[0] = {
      ...mappings.tables[1]!.columns[0]!,
      status: "source_removed",
    } as never;
    return mappings;
  };
  const withDrop = (mappings: object, role: "viewer" | "editor") => {
    const inner = backend(mappings, role);
    return (r: ApiRequest) =>
      r.method === "POST" && r.path.endsWith("/staging/drop-removed")
        ? json({ change_set_id: CHANGE_SET, items: 2, conflicts: 0 })
        : inner(r);
  };

  it("names what is gone and proposes the Change Set once", async () => {
    const requests = renderApp(withDrop(removed(), "editor"), PATH);

    const strip = await screen.findByRole("status", {
      name: "Removed from the source",
    });
    expect(strip).toHaveTextContent("2 columns are gone from the source");
    expect(strip).toHaveTextContent(
      "stg_cbs_customers.customer_id, stg_cbs_accounts.account_id",
    );
    expect(strip).toHaveTextContent(
      "Fix what reads them in Core and Mart first, then drop them from Staging.",
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Drop removed columns" }),
    );

    expect(await screen.findByText("Change Set proposed")).toBeInTheDocument();
    expect(
      screen.getByRole("status", { name: "Removed from the source" }),
    ).toHaveTextContent(
      "drop 2 columns from Staging. Nothing changes until it is approved.",
    );
    expect(
      screen.getByRole("link", { name: "Review Change Set" }),
    ).toHaveAttribute(
      "href",
      `/workspaces/${WORKSPACE_ID}/change-sets/${CHANGE_SET}`,
    );
    expect(
      requests.filter((r) => r.path.endsWith("/staging/drop-removed")),
    ).toHaveLength(1);
  });

  it("is hidden from a viewer", async () => {
    renderApp(withDrop(removed(), "viewer"), PATH);

    await screen.findByRole("region", {
      name: "Mappings of stg_cbs_customers",
    });
    expect(screen.queryByText(/gone from the source/)).not.toBeInTheDocument();
  });

  it("is not shown when no object is removed", async () => {
    renderApp(withDrop(MAPPINGS, "editor"), PATH);

    await screen.findByRole("region", {
      name: "Mappings of stg_cbs_customers",
    });
    expect(screen.queryByText(/gone from the source/)).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Drop removed columns" }),
    ).not.toBeInTheDocument();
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
