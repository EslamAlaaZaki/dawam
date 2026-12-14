import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { DwSuggestion } from "../api/dwGeneration";
import type { DwColumn, DwIndex, DwTable, DwTableSummary } from "../api/dwModel";
import type { Me } from "../api/queries";
import type { Workspace } from "../api/workspaces";
import {
  apiError,
  json,
  noContent,
  renderApp,
  setCsrfCookie,
  type ApiRequest,
} from "../test/renderApp";
import { selectOption } from "../test/selectOption";
import { ModelTableDetails } from "./ModelTableDetails";

const WORKSPACE_ID = "11111111-1111-4111-8111-111111111111";
const PATH = `/workspaces/${WORKSPACE_ID}?folder=dw/core/model`;
const DW = `/api/v1/workspaces/${WORKSPACE_ID}/data-warehouse`;
const TABLE_ID = "a0000000-0000-4000-8000-000000000001";

const ADA: Me = {
  id: "8d6f1c1e-1f43-4c1b-9b8f-5a1f2b3c4d5e",
  email: "ada@example.com",
  display_name: "Ada Lovelace",
  system_role: "user",
  must_change_password: false,
};

const WORKSPACE: Workspace = {
  id: WORKSPACE_ID,
  name: "Retail DW",
  description: "",
  domain: "",
  role: "editor",
  permissions: ["dw_schema.edit", "workspace.view"],
  status: "active",
  archived_at: null,
  version: 1,
  created_at: "2026-01-05T09:00:00Z",
  updated_at: "2026-01-05T09:00:00Z",
};

function column(n: number, name: string): DwColumn {
  return {
    id: `c0000000-0000-4000-8000-00000000000${n}`,
    table_id: TABLE_ID,
    name,
    ordinal: n,
    data_type: { type: "bigint", length: null, precision: null, scale: null },
    is_nullable: false,
    role: "attribute",
    additivity: null,
    scd_type_override: null,
    references_table_id: null,
    role_name: null,
    description: "",
    semantic_type: null,
    is_system: false,
    version: 1,
    naming_violations: [],
    review_flags: [],
  };
}

const CUSTOMER = column(1, "customer_key");
const BRANCH = column(2, "branch_key");
const DAY = column(3, "date_key");

const BY_CUSTOMER: DwIndex = {
  id: "i0000000-0000-4000-8000-000000000001",
  name: "ix_fact_sales_customer_key_date_key",
  columns: [
    { id: CUSTOMER.id, name: CUSTOMER.name },
    { id: DAY.id, name: DAY.name },
  ],
  version: 1,
  generated: true,
  edited_fields: [],
};

const SALES: DwTable = {
  id: TABLE_ID,
  layer: "core",
  name: "fact_sales",
  kind: "fact",
  fact_type: "transactional",
  grain: "One row per sale.",
  is_aggregate: false,
  scd_type: null,
  is_conformed: false,
  unknown_member: null,
  description: "",
  columns: [CUSTOMER, BRANCH, DAY],
  created_at: "2026-01-05T09:00:00Z",
  updated_at: "2026-01-05T09:00:00Z",
  version: 1,
  naming_violations: [],
  review_flags: [],
  indexes: [BY_CUSTOMER],
};

function summary(t: DwTable): DwTableSummary {
  return {
    id: t.id,
    layer: t.layer,
    name: t.name,
    kind: t.kind,
    fact_type: t.fact_type,
    grain: t.grain,
    is_aggregate: t.is_aggregate,
    scd_type: t.scd_type,
    is_conformed: t.is_conformed,
    description: t.description,
    column_count: t.columns.length,
    version: t.version,
    naming_violation_count: 0,
    measure_count: 0,
    fk_count: 0,
    references: [],
    edited: false,
    index_count: (t.indexes ?? []).length,
  };
}

const INDEX_ROW: DwSuggestion = {
  id: "s2",
  layer: "core",
  object_layer: "core",
  kind: "index",
  position: 1,
  table_id: TABLE_ID,
  table_name: "fact_sales",
  table_exists: true,
  table_kind: "fact",
  column_name: null,
  depends_on: ["s1"],
  table: null,
  column: null,
  index: {
    name: "ix_fact_sales_channel_date_key",
    columns: ["channel", "date_key"],
    why: "The channel KPI filters on it.",
  },
  changes: [],
  job_id: null,
  created_at: "2026-12-02T10:00:00Z",
};

const COLUMN_ROW: DwSuggestion = {
  ...INDEX_ROW,
  id: "s1",
  kind: "column",
  position: 0,
  depends_on: [],
  index: null,
  column_name: "channel",
  column: {
    name: "channel",
    data_type: { type: "string", length: 20 },
    role: "attribute",
    additivity: null,
    references: null,
    role_name: null,
    lookup: [],
    as_of: null,
    dawam: false,
  },
};

function backend(
  {
    platform = "postgresql",
    table = SALES,
    suggestions = [],
  }: { platform?: string; table?: DwTable; suggestions?: DwSuggestion[] } = {},
  handle: (r: ApiRequest) => Response | undefined = () => undefined,
) {
  return (r: ApiRequest) => {
    const answer = handle(r);
    if (answer) {
      return answer;
    }
    switch (`${r.method} ${r.path}`) {
      case "GET /api/v1/me":
        return json(ADA);
      case `GET /api/v1/workspaces/${WORKSPACE_ID}`:
        return json(WORKSPACE);
      case `GET /api/v1/workspaces/${WORKSPACE_ID}/members`:
        return json({ items: [] });
      case `GET ${DW}`:
        return json({ set_up: true, version: 1, target_platform: platform });
      case `GET /api/v1/workspaces/${WORKSPACE_ID}/systems`:
        return json({ items: [], next_cursor: null });
      case `GET ${DW}/generation/core`:
      case `GET ${DW}/generation/mart`:
        return json({ job: null, blocked: null });
      case `GET ${DW}/suggestions`:
        return json({ items: r.query.layer === "core" ? suggestions : [] });
      case `GET ${DW}/tables`:
        return json({ items: r.query.layer === "core" ? [summary(table)] : [] });
      case `GET ${DW}/tables/${TABLE_ID}`:
        return json(table);
    }
    return undefined;
  };
}

async function indexes() {
  const tab = await screen.findByRole("tab", { name: /^Keys and relationships/ });
  if (tab.getAttribute("aria-selected") === "false") {
    fireEvent.mouseDown(tab, { button: 0 });
  }
  return screen.findByRole("region", { name: "Indexes of fact_sales" });
}

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

describe("a table's Indexes", () => {
  it("lists each index by DAWAM's name with its columns in order", async () => {
    renderApp(backend({ suggestions: [COLUMN_ROW, INDEX_ROW] }), PATH);

    expect(await screen.findByRole("tab", { name: "Keys and relationships 1 suggested" }))
      .toHaveAttribute("aria-selected", "false");
    expect(screen.queryByRole("region", { name: "Indexes of fact_sales" })).not.toBeInTheDocument();
    const section = await indexes();
    expect(within(section).getByRole("heading", { name: "Indexes 1" })).toBeInTheDocument();
    expect(section).toHaveTextContent("Created with the table in the DDL.");
    const row = within(section).getByRole("row", { name: /ix_fact_sales_customer_key_date_key/ });
    expect(row).toHaveTextContent("1customer_key2date_key");
    expect(within(row).queryByText("Edited")).not.toBeInTheDocument();
    expect(within(section).getByText("1 suggested")).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Columns" })).toHaveTextContent("1 index");
  });

  it("jumps to Suggested showing this table's index suggestions", async () => {
    renderApp(backend({ suggestions: [COLUMN_ROW, INDEX_ROW] }), PATH);

    fireEvent.click(within(await indexes()).getByText("1 suggested"));

    expect(await screen.findByRole("button", { name: /Indexes/, pressed: true })).toBeVisible();
    const grid = await screen.findByRole("table", { name: "Suggested changes" });
    expect(within(grid).getByText("ix_fact_sales_channel_date_key")).toBeInTheDocument();
    expect(within(grid).queryByText("New column")).not.toBeInTheDocument();
  });

  it("says so when there is none", async () => {
    renderApp(backend({ table: { ...SALES, indexes: [] } }), PATH);

    expect(await indexes()).toHaveTextContent("No indexes yet. Generate suggests them, or add one.");
  });

  it("only explains itself on a platform without indexes", async () => {
    renderApp(backend({ platform: "snowflake" }), PATH);

    const section = await indexes();
    expect(section).toHaveTextContent(
      "Snowflake has no indexes, so DAWAM suggests and creates none for this Data Warehouse.",
    );
    expect(within(section).queryByRole("button", { name: "Add index" })).toBeNull();
    expect(screen.getByRole("group", { name: "Columns" })).not.toHaveTextContent("index");
  });
});

describe("the index form", () => {
  it("adds an index on columns in the order chosen, naming it as DAWAM will", async () => {
    const requests = renderApp(
      backend({}, (r) =>
        r.method === "POST" && r.path === `${DW}/tables/${TABLE_ID}/indexes`
          ? json({ ...BY_CUSTOMER, id: "new" }, 201)
          : undefined,
      ),
      PATH,
    );

    fireEvent.click(within(await indexes()).getByRole("button", { name: "Add index" }));
    const form = await screen.findByRole("form", { name: "Add an index" });
    const pick = within(form).getByRole("combobox", { name: "Column to add" });
    selectOption(pick, DAY.name);
    fireEvent.click(within(form).getByRole("button", { name: "Add" }));
    selectOption(pick, BRANCH.name);
    fireEvent.click(within(form).getByRole("button", { name: "Add" }));
    expect(form).toHaveTextContent("ix_fact_sales_date_key_branch_key");
    fireEvent.click(within(form).getByRole("button", { name: "Move branch_key up" }));
    expect(form).toHaveTextContent("ix_fact_sales_branch_key_date_key");
    expect(form).toHaveTextContent("Order matters");
    fireEvent.click(within(form).getByRole("button", { name: "Add index" }));

    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(requests.find((r) => r.method === "POST")?.body).toEqual({
      columns: [BRANCH.id, DAY.id],
    });
  });

  it("shows the server's refusal of a duplicate", async () => {
    renderApp(
      backend({}, (r) =>
        r.method === "POST"
          ? apiError(
              409,
              "index_exists",
              "This table already has an index on these columns, in this order.",
            )
          : undefined,
      ),
      PATH,
    );

    fireEvent.click(within(await indexes()).getByRole("button", { name: "Add index" }));
    const form = await screen.findByRole("form", { name: "Add an index" });
    selectOption(within(form).getByRole("combobox", { name: "Column to add" }), CUSTOMER.name);
    fireEvent.click(within(form).getByRole("button", { name: "Add" }));
    fireEvent.click(within(form).getByRole("button", { name: "Add index" }));

    expect(
      await within(form).findByText(
        "This table already has an index on these columns, in this order.",
      ),
    ).toBeInTheDocument();
  });

  it("reorders an index with its version, marked as the member's edit", async () => {
    const requests = renderApp(
      backend({}, (r) =>
        r.method === "PATCH" ? json({ ...BY_CUSTOMER, version: 2 }) : undefined,
      ),
      PATH,
    );

    fireEvent.click(
      within(await indexes()).getByRole("button", {
        name: "Edit ix_fact_sales_customer_key_date_key",
      }),
    );
    const form = await screen.findByRole("form", {
      name: "Edit ix_fact_sales_customer_key_date_key",
    });
    expect(form).toHaveTextContent("What you change here is marked as your edit.");
    fireEvent.click(within(form).getByRole("button", { name: "Move date_key up" }));
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    const patch = requests.find((r) => r.method === "PATCH");
    expect(patch?.path).toBe(`${DW}/tables/${TABLE_ID}/indexes/${BY_CUSTOMER.id}`);
    expect(patch?.body).toEqual({ version: 1, columns: [DAY.id, CUSTOMER.id] });
  });

  it("deletes an index", async () => {
    const requests = renderApp(
      backend({}, (r) => (r.method === "DELETE" ? noContent() : undefined)),
      PATH,
    );

    fireEvent.click(
      within(await indexes()).getByRole("button", {
        name: "Edit ix_fact_sales_customer_key_date_key",
      }),
    );
    const form = await screen.findByRole("form", {
      name: "Edit ix_fact_sales_customer_key_date_key",
    });
    fireEvent.click(within(form).getByRole("button", { name: "Delete index" }));

    await waitFor(() =>
      expect(requests.find((r) => r.method === "DELETE")?.path).toBe(
        `${DW}/tables/${TABLE_ID}/indexes/${BY_CUSTOMER.id}`,
      ),
    );
  });
});

describe("deleting a column an index uses", () => {
  it("confirms first, naming the indexes that go with it", async () => {
    const requests = renderApp(
      backend({}, (r) => (r.method === "DELETE" ? noContent() : undefined)),
      PATH,
    );

    fireEvent.click(
      within(await screen.findByRole("region", { name: "Table fact_sales" })).getByRole("button", {
        name: "Edit date_key",
      }),
    );
    const form = await screen.findByRole("form", { name: "Edit date_key" });
    fireEvent.click(within(form).getByRole("button", { name: "Delete column" }));

    const confirm = await screen.findByRole("dialog", { name: /Delete core\.fact_sales\.date_key/ });
    expect(confirm).toHaveTextContent("These indexes use it, so they are deleted too:");
    expect(within(confirm).getByRole("list")).toHaveTextContent(
      "ix_fact_sales_customer_key_date_key",
    );
    expect(requests.some((r) => r.method === "DELETE")).toBe(false);
    fireEvent.click(within(confirm).getByRole("button", { name: "Delete column and 1 index" }));

    await waitFor(() =>
      expect(requests.find((r) => r.method === "DELETE")?.path).toBe(
        `${DW}/tables/${TABLE_ID}/columns/${DAY.id}`,
      ),
    );
  });
});

describe("index suggestions", () => {
  it("show the index, its columns and why, and what they need", async () => {
    renderApp(backend({ suggestions: [COLUMN_ROW, INDEX_ROW] }), `${PATH}&tab=suggested`);

    const grid = await screen.findByRole("table", { name: "Suggested changes" });
    const row = within(grid).getByRole("row", { name: /ix_fact_sales_channel_date_key/ });
    expect(row).toHaveTextContent("Add");
    expect(row).toHaveTextContent("On (channel, date_key) · The channel KPI filters on it.");
    expect(within(row).getAllByText("channel").length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: /Indexes/ })).toHaveTextContent("1");

    fireEvent.click(row);
    expect(await screen.findByText("Columns, in order")).toBeInTheDocument();
    expect(screen.getByText(/which is still waiting/)).toBeInTheDocument();
  });

  it("list a new table's indexes in its details", async () => {
    const table: DwSuggestion = {
      ...INDEX_ROW,
      id: "s3",
      kind: "table",
      depends_on: [],
      index: null,
      table_exists: false,
      table_name: "fact_visits",
      table_id: "t-new",
      table: {
        kind: "fact",
        name: "fact_visits",
        description: "",
        grain: "One row per visit.",
        fact_type: "transactional",
        scd_type: null,
        is_aggregate: false,
        columns: [],
        indexes: [{ name: "ix_fact_visits_date_key", columns: ["date_key"], why: "Dates." }],
      },
    };
    renderApp(backend({ suggestions: [table] }), `${PATH}&tab=suggested`);

    const grid = await screen.findByRole("table", { name: "Suggested changes" });
    const row = within(grid).getByRole("row", { name: /^Add.*fact_visits/ });
    expect(row).toHaveTextContent("1 index");
    fireEvent.click(row);
    expect(await within(grid).findByText("ix_fact_visits_date_key")).toBeInTheDocument();
    expect(within(grid).getByText("Dates.")).toBeInTheDocument();
  });
});

describe("the diagram's table details", () => {
  it("lists the indexes on a platform that has them", () => {
    render(
      <ModelTableDetails
        table={SALES}
        tables={new Map([[SALES.id, SALES]])}
        onClose={() => undefined}
        onOpenTable={() => undefined}
        platform="postgresql"
      />,
    );

    const indexTable = screen.getByRole("table", { name: "Indexes" });
    expect(indexTable).toHaveTextContent("ix_fact_sales_customer_key_date_key");
    expect(indexTable).toHaveTextContent("(customer_key, date_key)");
  });

  it("leaves them out where the platform has none", () => {
    render(
      <ModelTableDetails
        table={SALES}
        tables={new Map([[SALES.id, SALES]])}
        onClose={() => undefined}
        onOpenTable={() => undefined}
        platform="bigquery"
      />,
    );

    expect(screen.queryByRole("heading", { name: "Indexes" })).toBeNull();
  });
});
