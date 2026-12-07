import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Me } from "../api/queries";
import type {
  SchemaSearchHit,
  SnapshotSummary,
  SourceSchema,
} from "../api/snapshots";
import type { SourceSystem } from "../api/systems";
import type { Workspace } from "../api/workspaces";
import {
  json,
  renderApp,
  setCsrfCookie,
  type ApiRequest,
} from "../test/renderApp";
import { CodePreview } from "./parts";

const WORKSPACE_ID = "11111111-1111-4111-8111-111111111111";
const API = `/api/v1/workspaces/${WORKSPACE_ID}`;

const ADA: Me = {
  id: "8d6f1c1e-1f43-4c1b-9b8f-5a1f2b3c4d5e",
  email: "ada@example.com",
  display_name: "Ada Lovelace",
  system_role: "user",
  must_change_password: false,
};

const VIEWER: Workspace = {
  id: WORKSPACE_ID,
  name: "Retail DW",
  description: "",
  domain: "",
  role: "viewer",
  permissions: ["job.cancel_own", "workspace.view"],
  status: "active",
  archived_at: null,
  version: 1,
  created_at: "2026-01-05T09:00:00Z",
  updated_at: "2026-01-05T09:00:00Z",
};

const CBS: SourceSystem = {
  id: "33333333-3333-4333-8333-333333333333",
  workspace_id: WORKSPACE_ID,
  name: "Core Banking",
  code: "cbs",
  description: "",
  business_owner: "",
  technical_owner: "",
  version: 1,
  code_locked: false,
  created_at: "2026-01-05T09:00:00Z",
  updated_at: "2026-01-05T09:00:00Z",
};
const SYSTEM = `${API}/systems/${CBS.id}`;
const FOLDER = `/workspaces/${WORKSPACE_ID}?folder=systems/${CBS.id}/source-schema`;

const SUMMARY: SnapshotSummary = {
  id: "55555555-5555-4555-8555-555555555555",
  source_system_id: CBS.id,
  origin: "connection",
  job_id: null,
  taken_at: "2026-01-05T10:00:00Z",
  is_latest: true,
  schema_count: 1,
  table_count: 2,
  column_count: 3,
  routine_count: 1,
};

const SCHEMA: SourceSchema = {
  ...SUMMARY,
  db_schemas: [{ id: "a1", name: "core", status: "present" }],
  tables: [
    {
      id: "t1",
      db_schema: "core",
      name: "customers",
      kind: "table",
      status: "present",
      view_definition: null,
      row_estimate: 1200,
      comment: "One row per bank customer",
      columns: [
        {
          id: "c1",
          name: "cust_no",
          status: "present",
          ordinal: 1,
          data_type: "integer",
          is_nullable: false,
          is_pk: true,
          default: null,
          comment: null,
        },
      ],
      constraints: [
        {
          name: "customers_pkey",
          type: "pk",
          columns: ["cust_no"],
          ref_table_id: null,
          ref_db_schema: null,
          ref_table: null,
          ref_columns: [],
        },
      ],
      indexes: [
        {
          name: "customers_lower_idx",
          columns: ["lower(email)"],
          is_unique: false,
        },
      ],
    },
    {
      id: "t2",
      db_schema: "core",
      name: "customer_balances",
      kind: "view",
      status: "present",
      view_definition: "SELECT cust_no FROM core.customers",
      row_estimate: null,
      comment: null,
      columns: [],
      constraints: [],
      indexes: [],
    },
  ],
  routines: [
    {
      id: "r1",
      db_schema: "core",
      name: "account_turnover",
      kind: "function",
      status: "present",
      signature: "p_acct integer",
      definition: "SELECT sum(amount) FROM core.transactions",
    },
  ],
  removed_columns: [
    {
      id: "c2",
      table_id: "t1",
      name: "legacy_code",
      status: "source_removed",
      data_type: "text",
    },
  ],
  removed_tables: [
    {
      id: "t3",
      db_schema: "core",
      name: "old_ledger",
      kind: "table",
      status: "source_removed",
    },
  ],
};

const HITS: SchemaSearchHit[] = [
  {
    kind: "column",
    id: "c1",
    name: "cust_no",
    db_schema: "core",
    table: "customers",
    status: "present",
  },
];

function backend(searches: string[]) {
  return (r: ApiRequest) => {
    switch (`${r.method} ${r.path}`) {
      case "GET /api/v1/me":
        return json(ADA);
      case `GET ${API}`:
        return json(VIEWER);
      case `GET ${API}/systems`:
        return json({ items: [CBS], next_cursor: null });
      case `GET ${API}/progress`:
        return json({
          source_analysis: [],
          kpis: { status: "not_started" },
          dw_modeling: [],
        });
      case `GET ${API}/jobs`:
        return json({ items: [], next_cursor: null });
      case `GET ${SYSTEM}/snapshots`:
        return json({ items: [SUMMARY] });
      case `GET ${SYSTEM}/schema`:
        return json(SCHEMA);
      case `GET ${SYSTEM}/schema/search`:
        searches.push(r.query.q ?? "");
        return json({ items: HITS });
    }
    return undefined;
  };
}

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

describe("the Source Schema browser", () => {
  it("shows Database Schemas with their tables, views and routines, and flags removed objects", async () => {
    renderApp(backend([]), FOLDER);

    const tables = await screen.findByRole("list", { name: "Tables of core" });
    expect(within(tables).getByText("customers")).toBeInTheDocument();
    expect(
      within(tables).getByText("old_ledger").closest("li"),
    ).toHaveTextContent("removed from the source");
    const views = screen.getByRole("list", { name: "Views of core" });
    expect(within(views).getByText("customer_balances")).toBeInTheDocument();
    const functions = screen.getByRole("list", { name: "Functions of core" });
    expect(functions).toHaveTextContent("account_turnover(p_acct integer)");
    expect(
      screen.getByRole("list", { name: "Procedures of core" }),
    ).toHaveTextContent("None");
  });

  it("folds a group of the tree", async () => {
    renderApp(backend([]), FOLDER);

    const group = await screen.findByRole("button", { name: /^Views/ });
    expect(group).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(group);

    expect(group).toHaveAttribute("aria-expanded", "false");
    expect(
      screen.queryByRole("list", { name: "Views of core" }),
    ).not.toBeInTheDocument();
  });

  it("opens a table with its columns, keys, indexes and row estimate, and no database comment", async () => {
    renderApp(backend([]), FOLDER);

    fireEvent.click(await screen.findByRole("button", { name: "customers" }));

    const page = await screen.findByRole("region", {
      name: "Table core.customers",
    });
    expect(page).toHaveTextContent("Rows~1,200");
    expect(page).not.toHaveTextContent("One row per bank customer");
    expect(
      within(page).queryByRole("columnheader", { name: "Comment" }),
    ).not.toBeInTheDocument();
    expect(
      within(page).getByRole("columnheader", { name: "Description" }),
    ).toBeInTheDocument();
    const row = within(page).getByText("legacy_code").closest("tr");
    expect(row).toHaveTextContent("removed from the source");
    expect(within(page).getByText("cust_no").closest("tr")).toHaveTextContent(
      "PK",
    );
    fireEvent.mouseDown(
      within(page).getByRole("tab", { name: /Keys and relationships/ }),
    );
    const keys = await within(page).findByRole("table", { name: "Keys" });
    expect(keys).toHaveTextContent("PK");
    expect(keys).toHaveTextContent("customers_pkey");
    expect(keys).toHaveTextContent("cust_no");
    expect(
      within(page).getByRole("table", { name: "Indexes" }),
    ).toHaveTextContent("customers_lower_idx");
  });

  it("shows a view's definition and a routine's code", async () => {
    renderApp(backend([]), FOLDER);

    fireEvent.click(
      await screen.findByRole("button", { name: "customer_balances" }),
    );
    expect(
      await screen.findByText("SELECT cust_no FROM core.customers"),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /account_turnover/ }));
    expect(
      await screen.findByText("SELECT sum(amount) FROM core.transactions"),
    ).toBeInTheDocument();
  });

  it("cuts a long definition to 12 lines and copies the whole of it", async () => {
    const full = Array.from({ length: 30 }, (_, i) => `line ${i + 1}`).join("\n");
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });
    render(<CodePreview code={full} />);
    expect(screen.getByText("line 12")).toBeInTheDocument();
    expect(screen.queryByText("line 13")).not.toBeInTheDocument();
    expect(screen.getByText("…")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Copy definition" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(full));
  });

  it("tells the member when the definition could not be copied", async () => {
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: vi.fn().mockRejectedValue(new Error("denied")) },
      configurable: true,
    });
    renderApp(backend([]), FOLDER);
    fireEvent.click(
      await screen.findByRole("button", { name: "customer_balances" }),
    );
    fireEvent.click(await screen.findByRole("button", { name: "Copy definition" }));
    expect(
      await screen.findByText("Could not copy the definition."),
    ).toBeInTheDocument();
  });

  it("filters the tree by table, column, routine or Database Schema name", async () => {
    const searches: string[] = [];
    renderApp(backend(searches), FOLDER);
    const search = await screen.findByLabelText("Search by name");
    const tree = screen.getByRole("list", { name: "Database Schemas" });

    // A column name keeps its table; the rest of the tree hides, and no result list shows.
    fireEvent.change(search, { target: { value: "CUST_NO" } });
    expect(within(tree).getByRole("button", { name: "customers" })).toBeInTheDocument();
    expect(within(tree).queryByRole("button", { name: "customer_balances" })).toBeNull();
    expect(within(tree).queryByRole("button", { name: /account_turnover/ })).toBeNull();
    expect(screen.queryByRole("list", { name: "Search results" })).toBeNull();
    fireEvent.click(within(tree).getByRole("button", { name: "customers" }));
    expect(
      await screen.findByRole("region", { name: "Table core.customers" }),
    ).toBeInTheDocument();

    fireEvent.change(search, { target: { value: "turnover" } });
    expect(within(tree).getByRole("button", { name: /account_turnover/ })).toBeInTheDocument();
    expect(within(tree).queryByRole("button", { name: "customers" })).toBeNull();

    // A Database Schema's name keeps everything in it.
    fireEvent.change(search, { target: { value: "core" } });
    expect(within(tree).getByRole("button", { name: "customers" })).toBeInTheDocument();
    expect(within(tree).getByRole("button", { name: "customer_balances" })).toBeInTheDocument();

    fireEvent.change(search, { target: { value: "zzz" } });
    expect(screen.getByText("No table, column or routine matches.")).toBeInTheDocument();
    expect(searches).toEqual([]);
  });
});
