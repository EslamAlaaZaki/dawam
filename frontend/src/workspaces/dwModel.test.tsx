import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { DwColumn, DwTable, DwTableSummary } from "../api/dwModel";
import type { Me } from "../api/queries";
import type { Workspace, WorkspaceRole } from "../api/workspaces";
import { openMenu } from "../test/menus";
import { currentLocation } from "../test/navigation";
import {
  apiError,
  json,
  noContent,
  renderApp,
  setCsrfCookie,
  type ApiRequest,
} from "../test/renderApp";
import { selectOption } from "../test/selectOption";

const WORKSPACE_ID = "11111111-1111-4111-8111-111111111111";
const PATH = `/workspaces/${WORKSPACE_ID}`;
const TABLES = `/api/v1/workspaces/${WORKSPACE_ID}/data-warehouse/tables`;

const ADA: Me = {
  id: "8d6f1c1e-1f43-4c1b-9b8f-5a1f2b3c4d5e",
  email: "ada@example.com",
  display_name: "Ada Lovelace",
  system_role: "user",
  must_change_password: false,
};

function workspace(role: WorkspaceRole): Workspace {
  return {
    id: WORKSPACE_ID,
    name: "Retail DW",
    description: "",
    domain: "",
    role,
    permissions:
      role === "viewer"
        ? ["workspace.view"]
        : role === "owner"
          ? ["dw_schema.edit", "objects.delete", "workspace.view"]
          : ["dw_schema.edit", "workspace.view"],
    status: "active",
    archived_at: null,
    version: 1,
    created_at: "2026-01-05T09:00:00Z",
    updated_at: "2026-01-05T09:00:00Z",
  };
}

const KEY: DwColumn = {
  id: "c0000000-0000-4000-8000-000000000001",
  table_id: "a0000000-0000-4000-8000-000000000002",
  name: "dim_customer_key",
  ordinal: 1,
  data_type: { type: "bigint", length: null, precision: null, scale: null },
  is_nullable: false,
  role: "sk",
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

const HASH: DwColumn = {
  ...KEY,
  id: "c0000000-0000-4000-8000-000000000002",
  name: "row_hash",
  ordinal: 2,
  data_type: { type: "string", length: 64, precision: null, scale: null },
  role: "row_hash",
  is_system: true,
};

const CUSTOMER: DwTable = {
  id: "a0000000-0000-4000-8000-000000000002",
  layer: "core",
  name: "dim_customer",
  kind: "dimension",
  fact_type: null,
  grain: null,
  is_aggregate: false,
  scd_type: 2,
  is_conformed: true,
  unknown_member: { surrogate_key: -1, defaults: {} },
  description: "",
  columns: [KEY, HASH],
  created_at: "2026-01-05T09:00:00Z",
  updated_at: "2026-01-05T09:00:00Z",
  version: 1,
  naming_violations: [],
  review_flags: [],
};

const SALES: DwTable = {
  ...CUSTOMER,
  id: "a0000000-0000-4000-8000-000000000001",
  name: "fact_sales",
  kind: "fact",
  fact_type: "transactional",
  grain: "One row per order line",
  scd_type: null,
  is_conformed: false,
  unknown_member: null,
  columns: [],
};

function summary(table: DwTable): DwTableSummary {
  const {
    columns,
    unknown_member,
    created_at,
    updated_at,
    naming_violations,
    ...rest
  } = table;
  void unknown_member;
  void created_at;
  void updated_at;
  return {
    ...rest,
    column_count: columns.length,
    naming_violation_count: naming_violations.length,
    measure_count: columns.filter((c) => c.role === "measure").length,
    fk_count: columns.filter((c) => c.role === "fk").length,
    references: columns.flatMap((c) => (c.references_table_id ? [c.references_table_id] : [])),
    edited: false,
    index_count: (table.indexes ?? []).length,
  } as DwTableSummary;
}

function backend(
  role: WorkspaceRole,
  tables: DwTable[],
  handle: (r: ApiRequest) => Response | undefined = () => undefined,
) {
  return (r: ApiRequest) => {
    const key = `${r.method} ${r.path}`;
    switch (key) {
      case "GET /api/v1/me":
        return json(ADA);
      case `GET /api/v1/workspaces/${WORKSPACE_ID}`:
        return json(workspace(role));
      case `GET /api/v1/workspaces/${WORKSPACE_ID}/members`:
        return json({ items: [] });
      case `GET /api/v1/workspaces/${WORKSPACE_ID}/data-warehouse`:
        return json({ set_up: true, version: 1 });
      case `GET /api/v1/workspaces/${WORKSPACE_ID}/systems`:
        return json({ items: [], next_cursor: null });
      case `GET /api/v1/workspaces/${WORKSPACE_ID}/data-warehouse/generation/core`:
      case `GET /api/v1/workspaces/${WORKSPACE_ID}/data-warehouse/generation/mart`:
        return handle(r) ?? json({ job: null, blocked: null });
      case `GET /api/v1/workspaces/${WORKSPACE_ID}/data-warehouse/suggestions`:
        return handle(r) ?? json({ items: [] });
      case `GET ${TABLES}`:
        return (
          handle(r) ??
          json({
            items: tables.filter((t) => t.layer === r.query.layer).map(summary),
          })
        );
    }
    const table = tables.find((t) => r.path === `${TABLES}/${t.id}`);
    if (table && r.method === "GET") {
      return json(table);
    }
    return handle(r);
  };
}

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

describe("the model folders", () => {
  it("lists Dimensions first, then Facts", async () => {
    renderApp(backend("viewer", [SALES, CUSTOMER]), `${PATH}?folder=dw/core/model`);

    const tree = await screen.findByRole("list", { name: "Core tables by kind" });
    const groups = within(tree)
      .getAllByRole("button", { name: /^(Facts|Dimensions)/ })
      .map((b) => b.textContent?.replace(/\d+$/, "").trim());
    expect(groups).toEqual(["Dimensions", "Facts"]);
  });

  it("lists a Layer's tables read-only for a viewer", async () => {
    renderApp(
      backend("viewer", [CUSTOMER, SALES]),
      `${PATH}?folder=dw/core/model`,
    );

    const tree = await screen.findByRole("list", { name: "Core tables by kind" });
    expect(within(tree).getByRole("button", { name: /Facts/ })).toBeInTheDocument();
    fireEvent.click(within(tree).getByRole("button", { name: "fact_sales" }));
    const fact = await screen.findByRole("region", { name: "Table fact_sales" });
    expect(fact).toHaveTextContent("Fact");
    expect(fact).toHaveTextContent("One row per order line");
    fireEvent.click(within(tree).getByRole("button", { name: "dim_customer" }));
    expect(await screen.findByRole("region", { name: "Table dim_customer" })).toHaveTextContent(
      "SCD 2",
    );
    expect(screen.queryByRole("button", { name: "Add table" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Generate Core layer/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: /Suggested/ })).not.toBeInTheDocument();
    expect(screen.getByText("Only owners and editors can edit the model.")).toBeInTheDocument();
  });

  it("searches the tree by column name as well as table name", async () => {
    renderApp(backend("viewer", [CUSTOMER, SALES]), `${PATH}?folder=dw/core/model`);

    const tree = await screen.findByRole("list", { name: "Core tables by kind" });
    const search = screen.getByLabelText("Search by name");
    expect(search).toHaveAttribute("placeholder", "A table or column");
    fireEvent.change(search, { target: { value: "ROW_HASH" } });
    expect(await within(tree).findByRole("button", { name: "dim_customer" })).toBeInTheDocument();
    expect(within(tree).queryByRole("button", { name: "fact_sales" })).not.toBeInTheDocument();
  });

  it("asks only for the Layer it is in", async () => {
    const requests = renderApp(
      backend("viewer", [{ ...SALES, layer: "mart" }]),
      `${PATH}?folder=dw/mart/model`,
    );

    expect(
      await screen.findByRole("region", { name: "Table fact_sales" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Mart model" })).toBeInTheDocument();
    expect(
      requests.some((r) => r.path === TABLES && r.query.layer === "mart"),
    ).toBe(true);
  });

  it("shows an empty state", async () => {
    renderApp(backend("viewer", []), `${PATH}?folder=dw/core/model`);

    expect(
      await screen.findByText(/No tables in the Core Layer yet/),
    ).toBeInTheDocument();
  });

  it("shows a table's columns, marking the ones DAWAM maintains", async () => {
    renderApp(backend("viewer", [CUSTOMER]), `${PATH}?folder=dw/core/model`);

    fireEvent.click(
      await screen.findByRole("button", { name: "dim_customer" }),
    );

    const details = await screen.findByRole("region", {
      name: "Table dim_customer",
    });
    // The unknown member (-1) is DAWAM's own convention: it is in the DDL, not on the page.
    expect(within(details).queryByText(/Unknown member/)).toBeNull();
    expect(within(details).getByRole("button", { name: "What are the roles?" })).toBeInTheDocument();
    expect(
      within(details).getByRole("button", { name: "What are the details?" }),
    ).toBeInTheDocument();
    expect(
      within(details).getByRole("row", { name: /dim_customer_key/ }),
    ).toHaveTextContent("Surrogate key");
    const hash = within(details).getByRole("row", { name: /row_hash/ });
    expect(hash).toHaveTextContent("DAWAM");
    expect(
      within(hash).queryByRole("button", { name: /Delete/ }),
    ).not.toBeInTheDocument();
  });
});

describe("model table keys and relationships", () => {
  const geography: DwTable = {
    ...CUSTOMER,
    id: "geography",
    name: "dim_geography",
    columns: [{ ...KEY, id: "geography-key", table_id: "geography", name: "geography_sk" }],
  };
  const customer: DwTable = {
    ...CUSTOMER,
    columns: [
      KEY,
      { ...KEY, id: "country", name: "country_code", ordinal: 2, role: "nk" },
      { ...KEY, id: "number", name: "customer_number", ordinal: 3, role: "nk" },
      {
        ...KEY,
        id: "customer-geography",
        name: "shipping_geography_sk",
        ordinal: 4,
        role: "fk",
        references_table_id: geography.id,
        role_name: "shipping",
      },
    ],
  };
  const martSales: DwTable = {
    ...SALES,
    id: "mart-sales",
    layer: "mart",
    name: "fact_sales_monthly",
    columns: [{
      ...KEY,
      id: "sales-customer",
      table_id: "mart-sales",
      name: "buyer_sk",
      role: "fk",
      references_table_id: customer.id,
      role_name: null,
    }],
  };

  async function openKeys() {
    fireEvent.mouseDown(await screen.findByRole("tab", { name: "Keys and relationships" }), {
      button: 0,
    });
  }

  it("groups model roles into keys and resolves the foreign key to its target surrogate key", async () => {
    let finishGeography: () => void = () => {};
    const geographyReady = new Promise<void>((resolve) => { finishGeography = resolve; });
    const respond = backend("viewer", [customer, geography, martSales]);
    const requests = renderApp(
      (request) => {
        if (request.path === `${TABLES}/${geography.id}`) {
          return geographyReady.then(() => json(geography));
        }
        if (request.path === `${TABLES}/${martSales.id}`) {
          return apiError(500, "internal_error", "Mart table unavailable");
        }
        return respond(request);
      },
      `${PATH}?folder=dw/core/model&table=${customer.id}`,
    );

    expect(await screen.findByRole("tab", { name: "Columns 4" })).toHaveAttribute("aria-selected", "true");
    expect(requests.filter((r) => r.path.startsWith(`${TABLES}/`)).map((r) => r.path))
      .toEqual([`${TABLES}/${customer.id}`]);
    await openKeys();

    const keys = screen.getByRole("table", { name: "Keys" });
    expect(within(keys).getByRole("row", { name: "Surrogate key dim_customer_key" })).toBeInTheDocument();
    const naturalKey = within(keys).getByRole("row", { name: /^Natural key/ });
    expect(within(naturalKey).getAllByText(/^(country_code|customer_number)$/).map((chip) => chip.textContent))
      .toEqual(["country_code", "customer_number"]);
    expect(within(keys).getByRole("row", { name: "Foreign key shipping_geography_sk → core.dim_geography" }))
      .toBeInTheDocument();
    const relationships = screen.getByRole("table", { name: "Table relationships" });
    expect(within(relationships).getByRole("row", { name: /many → one.*shipping_geography_sk.*core.dim_geography.*shipping/ }))
      .toBeInTheDocument();
    expect(await screen.findByText(/Could not load all relationships/)).toBeInTheDocument();
    expect(screen.getByText("Loading…")).toBeInTheDocument();

    finishGeography();
    expect(await within(keys).findByRole("row", { name: /Foreign key.*core.dim_geography.*\(geography_sk\)/ }))
      .toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText("Loading…")).not.toBeInTheDocument());

    fireEvent.click(within(relationships).getByRole("button", { name: "core.dim_geography" }));
    expect(await screen.findByRole("region", { name: "Table dim_geography" })).toBeInTheDocument();
    expect(new URLSearchParams(currentLocation().split("?")[1]).get("folder")).toBe("dw/core/model");
    expect(screen.getByRole("tab", { name: "Columns 1" })).toHaveAttribute("aria-selected", "true");
  });

  it("opens a Mart fact from its incoming Core relationship and follows the outgoing link back", async () => {
    renderApp(backend("viewer", [customer, martSales]), `${PATH}?folder=dw/core/model&table=${customer.id}`);

    await openKeys();
    const incoming = await screen.findByRole("row", { name: "one ← many buyer_sk ← mart.fact_sales_monthly —" });
    fireEvent.click(within(incoming).getByRole("button", { name: "mart.fact_sales_monthly" }));
    expect(await screen.findByRole("region", { name: "Table fact_sales_monthly" })).toBeInTheDocument();
    expect(new URLSearchParams(currentLocation().split("?")[1]).get("table")).toBe(martSales.id);
    expect(new URLSearchParams(currentLocation().split("?")[1]).get("folder")).toBe("dw/mart/model");

    await openKeys();
    const outgoing = await screen.findByRole("row", { name: "many → one buyer_sk → core.dim_customer —" });
    fireEvent.click(within(outgoing).getByRole("button", { name: "core.dim_customer" }));
    expect(await screen.findByRole("region", { name: "Table dim_customer" })).toBeInTheDocument();
    expect(new URLSearchParams(currentLocation().split("?")[1]).get("table")).toBe(CUSTOMER.id);
    expect(new URLSearchParams(currentLocation().split("?")[1]).get("folder")).toBe("dw/core/model");
  });

  it("shows empty states for a table without keys or relationships", async () => {
    renderApp(backend("viewer", [SALES]), `${PATH}?folder=dw/core/model`);

    await openKeys();
    expect(screen.getByText("No keys.")).toBeInTheDocument();
    expect(await screen.findByText("No relationships.")).toBeInTheDocument();
  });
});

describe("naming violations", () => {
  const VIOLATION = {
    code: "prefix",
    message: "A fact name should start with 'fact_'.",
    expected: "fact_",
  } as const;

  it("flags a table in the list and its violations on the table and its columns", async () => {
    const bad: DwTable = {
      ...CUSTOMER,
      name: "customer",
      naming_violations: [VIOLATION],
      columns: [
        {
          ...KEY,
          name: "CustomerKey",
          naming_violations: [
            {
              code: "case_style",
              message: "The name should be in lower case.",
              expected: "lower",
            },
          ],
        },
      ],
    };
    renderApp(backend("viewer", [bad]), `${PATH}?folder=dw/core/model`);

    const details = await screen.findByRole("region", {
      name: "Table customer",
    });
    expect(details).toHaveTextContent("Naming: 1 to fix");
    expect(
      within(details).getByRole("list", { name: "Naming violations" }),
    ).toHaveTextContent("should start with 'fact_'");
    expect(
      within(details).getByRole("row", { name: /CustomerKey/ }),
    ).toHaveTextContent("lower case");
  });
});

describe("adding a table", () => {
  it("lets an editor add a fact with its grain and fact type", async () => {
    const tables: DwTable[] = [];
    const requests = renderApp(
      backend("editor", tables, (r) => {
        if (r.method === "POST" && r.path === TABLES) {
          tables.push(SALES);
          return json(SALES, 201);
        }
      }),
      `${PATH}?folder=dw/core/model`,
    );

    fireEvent.click(await screen.findByRole("button", { name: "Add table" }));
    const form = await screen.findByRole("form", { name: "Add table" });
    fireEvent.change(within(form).getByLabelText("Name"), {
      target: { value: "fact_sales" },
    });
    fireEvent.change(within(form).getByLabelText(/^Grain/), {
      target: { value: "One row per order line" },
    });
    expect(within(form).getByRole("radio", { name: /^Transactional/ })).toBeChecked();
    fireEvent.click(within(form).getByRole("button", { name: "Add table" }));

    await screen.findByRole("region", { name: "Table fact_sales" });
    expect(requests.find((r) => r.method === "POST")?.body).toEqual({
      layer: "core",
      name: "fact_sales",
      kind: "fact",
      grain: "One row per order line",
      fact_type: "transactional",
    });
  });

  it("adds a dimension with an SCD type, conformed", async () => {
    const requests = renderApp(
      backend("editor", [], (r) =>
        r.method === "POST" && r.path === TABLES
          ? json(CUSTOMER, 201)
          : undefined,
      ),
      `${PATH}?folder=dw/core/model`,
    );

    fireEvent.click(await screen.findByRole("button", { name: "Add table" }));
    const form = await screen.findByRole("form", { name: "Add table" });
    fireEvent.change(within(form).getByLabelText("Name"), {
      target: { value: "dim_customer" },
    });
    fireEvent.click(within(form).getByRole("radio", { name: /^Dimension/ }));
    expect(within(form).queryByLabelText(/^Grain/)).not.toBeInTheDocument();
    fireEvent.click(within(form).getByRole("radio", { name: /^SCD 2/ }));
    fireEvent.click(within(form).getByLabelText(/^Conformed dimension/));
    fireEvent.click(within(form).getByRole("button", { name: "Add table" }));

    await waitFor(() =>
      expect(requests.some((r) => r.method === "POST")).toBe(true),
    );
    expect(requests.find((r) => r.method === "POST")?.body).toEqual({
      layer: "core",
      name: "dim_customer",
      kind: "dimension",
      scd_type: 2,
      is_conformed: true,
    });
  });

  it("shows the server's reason when it refuses", async () => {
    renderApp(
      backend("editor", [], (r) =>
        r.method === "POST" && r.path === TABLES
          ? apiError(
              409,
              "name_taken",
              "Another table in this Layer already has this name.",
            )
          : undefined,
      ),
      `${PATH}?folder=dw/core/model`,
    );

    fireEvent.click(await screen.findByRole("button", { name: "Add table" }));
    const form = await screen.findByRole("form", { name: "Add table" });
    fireEvent.change(within(form).getByLabelText("Name"), {
      target: { value: "dim_customer" },
    });
    fireEvent.click(within(form).getByRole("radio", { name: /^Dimension/ }));
    fireEvent.click(within(form).getByRole("button", { name: "Add table" }));

    expect(await within(form).findByRole("alert")).toHaveTextContent(
      "already has this name",
    );
  });
});

describe("editing a table", () => {
  it("adds a measure with its additivity", async () => {
    const requests = renderApp(
      backend("editor", [SALES], (r) =>
        r.method === "POST" && r.path === `${TABLES}/${SALES.id}/columns`
          ? json({ ...KEY, name: "amount" }, 201)
          : undefined,
      ),
      `${PATH}?folder=dw/core/model`,
    );

    fireEvent.click(await screen.findByRole("button", { name: "fact_sales" }));
    fireEvent.click(await screen.findByRole("button", { name: "Add column" }));
    const form = await screen.findByRole("form", { name: "Add column" });
    fireEvent.change(within(form).getByLabelText("Name"), {
      target: { value: "amount" },
    });
    selectOption(within(form).getByLabelText("Data type"), "decimal");
    fireEvent.change(within(form).getByLabelText("Precision"), {
      target: { value: "18" },
    });
    fireEvent.change(within(form).getByLabelText("Scale"), {
      target: { value: "2" },
    });
    fireEvent.click(within(form).getByRole("radio", { name: "Measure" }));
    expect(within(form).getByRole("radio", { name: /^Additive/ })).toBeChecked();
    fireEvent.click(within(form).getByRole("button", { name: "Add column" }));

    await waitFor(() =>
      expect(requests.some((r) => r.method === "POST")).toBe(true),
    );
    expect(requests.find((r) => r.method === "POST")?.body).toEqual({
      name: "amount",
      data_type: { type: "decimal", precision: 18, scale: 2 },
      role: "measure",
      additivity: "additive",
      is_nullable: true,
    });
  });

  it("adds a foreign key to a dimension with a role name", async () => {
    const requests = renderApp(
      backend("editor", [SALES, CUSTOMER], (r) =>
        r.method === "POST" && r.path === `${TABLES}/${SALES.id}/columns`
          ? json(KEY, 201)
          : undefined,
      ),
      `${PATH}?folder=dw/core/model`,
    );

    fireEvent.click(await screen.findByRole("button", { name: "fact_sales" }));
    fireEvent.click(await screen.findByRole("button", { name: "Add column" }));
    const form = await screen.findByRole("form", { name: "Add column" });
    fireEvent.change(within(form).getByLabelText("Name"), {
      target: { value: "order_date_key" },
    });
    fireEvent.click(within(form).getByRole("radio", { name: "Foreign key" }));
    selectOption(within(form).getByLabelText("References"), `${CUSTOMER.layer}.${CUSTOMER.name}`);
    fireEvent.change(within(form).getByLabelText(/^Role name/), {
      target: { value: "order_date" },
    });
    fireEvent.click(within(form).getByRole("button", { name: "Add column" }));

    await waitFor(() =>
      expect(requests.some((r) => r.method === "POST")).toBe(true),
    );
    expect(requests.find((r) => r.method === "POST")?.body).toMatchObject({
      name: "order_date_key",
      role: "fk",
      references_table_id: CUSTOMER.id,
      role_name: "order_date",
    });
  });

  it("opens a column's Edit dialog at once when the link names one", async () => {
    renderApp(
      backend("editor", [CUSTOMER]),
      `${PATH}?folder=dw/core/model&table=${CUSTOMER.id}&column=${KEY.id}`,
    );

    expect(
      await screen.findByRole("form", { name: "Edit dim_customer_key" }),
    ).toBeInTheDocument();
  });

  it("opens the table's Edit dialog at once when the link asks to rename it", async () => {
    renderApp(
      backend("editor", [SALES]),
      `${PATH}?folder=dw/core/model&table=${SALES.id}&rename=1`,
    );

    expect(
      await screen.findByRole("form", { name: "Edit fact_sales" }),
    ).toBeInTheDocument();
  });

  it("does not reopen the linked dialog when switching away and back", async () => {
    renderApp(
      backend("editor", [CUSTOMER, SALES]),
      `${PATH}?folder=dw/core/model&table=${CUSTOMER.id}&column=${KEY.id}`,
    );

    const form = await screen.findByRole("form", { name: "Edit dim_customer_key" });
    fireEvent.click(within(form).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("form")).toBeNull());
    fireEvent.click(await screen.findByRole("button", { name: "fact_sales" }));
    await screen.findByRole("region", { name: "Table fact_sales" });
    fireEvent.click(screen.getByRole("button", { name: "dim_customer" }));
    await screen.findByRole("region", { name: "Table dim_customer" });
    expect(screen.queryByRole("form")).toBeNull();
  });

  it("deletes a column and a table, confirming what the delete changes downstream", async () => {
    const impact = [
      {
        layer: "mart",
        action: "unmap",
        object_type: "dw_column",
        object_id: "d0000000-0000-4000-8000-000000000001",
        label: "mart.dim_customer.segment_code",
        reason: "direct copy: kept, mapping removed",
      },
      {
        layer: "mart",
        action: "unmap",
        object_type: "dw_table",
        object_id: "d0000000-0000-4000-8000-000000000002",
        label: "mart.fct_revenue_by_segment",
        reason: "its join reads it; mapping removed",
      },
      {
        layer: "kpi",
        action: "not_linked",
        object_type: "kpi",
        object_id: "d0000000-0000-4000-8000-000000000003",
        label: "Revenue by customer segment",
        reason: "links and formula removed",
      },
    ];
    const requests = renderApp(
      backend("owner", [CUSTOMER], (r) => {
        if (r.method === "DELETE") {
          return noContent();
        }
        if (r.path.endsWith("/delete-impact")) {
          return json({ items: r.path.includes("/columns/") ? impact : [] });
        }
        return undefined;
      }),
      `${PATH}?folder=dw/core/model`,
    );

    fireEvent.click(
      await screen.findByRole("button", { name: "dim_customer" }),
    );
    const details = await screen.findByRole("region", {
      name: "Table dim_customer",
    });
    fireEvent.click(
      within(details).getByRole("button", { name: "Edit dim_customer_key" }),
    );
    const columnForm = await screen.findByRole("form", { name: "Edit dim_customer_key" });
    fireEvent.click(within(columnForm).getByRole("button", { name: "Delete column" }));
    const confirm = await screen.findByRole("dialog", {
      name: "Delete core.dim_customer.dim_customer_key?",
    });
    const changes = await within(confirm).findByLabelText("What the delete changes");
    expect(changes).toHaveTextContent(
      "MartUnmapmart.dim_customer.segment_codedirect copy: kept, mapping removed" +
        "Unmapmart.fct_revenue_by_segmentits join reads it; mapping removed" +
        "KPIsNot linkedRevenue by customer segmentlinks and formula removed",
    );
    expect(confirm).toHaveTextContent(
      "Direct copies are kept, only their mapping is removed. Nothing is waiting for review afterwards.",
    );
    expect(requests.some((r) => r.method === "DELETE")).toBe(false);
    fireEvent.click(within(confirm).getByRole("button", { name: "Delete column" }));
    await waitFor(() =>
      expect(requests.find((r) => r.method === "DELETE")?.path).toBe(
        `${TABLES}/${CUSTOMER.id}/columns/${KEY.id}`,
      ),
    );

    openMenu(within(details).getByRole("button", { name: "More actions" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Delete table" }));
    const dialog = await screen.findByRole("dialog", { name: /Delete core.dim_customer/ });
    expect(dialog).toHaveTextContent("a later run may suggest it again");
    expect(await within(dialog).findByText("Nothing downstream reads it.")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete table" }));
    await waitFor(() =>
      expect(
        requests.filter((r) => r.method === "DELETE").map((r) => r.path),
      ).toContain(`${TABLES}/${CUSTOMER.id}`),
    );
  });

  it("shows a fact foreign key's lookup in Details, opening Core › Mappings", async () => {
    const fk: DwColumn = {
      ...KEY,
      id: "c0000000-0000-4000-8000-000000000009",
      table_id: SALES.id,
      name: "dim_customer_key",
      role: "fk",
      references_table_id: CUSTOMER.id,
      lookup: { nk_inputs: ["stg_orders.customer_no"], as_of_input: "stg_orders.order_date" },
    };
    renderApp(backend("editor", [CUSTOMER, { ...SALES, columns: [fk] }]), `${PATH}?folder=dw/core/model`);

    fireEvent.click(await screen.findByRole("button", { name: "fact_sales" }));
    const details = await screen.findByRole("region", { name: "Table fact_sales" });
    const lookup = within(details).getByRole("button", { name: /lookup on/ });
    expect(lookup).toHaveTextContent("lookup on stg_orders.customer_no as of order_date");

    fireEvent.click(lookup);
    expect(currentLocation()).toContain("folder=dw%2Fcore%2Fmappings");
  });

  it("offers deleting a table to editors too", async () => {
    renderApp(backend("editor", [CUSTOMER]), `${PATH}?folder=dw/core/model`);

    fireEvent.click(
      await screen.findByRole("button", { name: "dim_customer" }),
    );
    const details = await screen.findByRole("region", {
      name: "Table dim_customer",
    });
    expect(
      within(details).getByRole("button", { name: "Edit dim_customer_key" }),
    ).toBeTruthy();
    openMenu(within(details).getByRole("button", { name: "More actions" }));
    expect(await screen.findByRole("menuitem", { name: "Edit table" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "Delete table" })).toBeInTheDocument();
  });

  it("saves a table's changes with its version", async () => {
    const requests = renderApp(
      backend("editor", [SALES], (r) =>
        r.method === "PATCH"
          ? json({ ...SALES, description: "Sales", version: 2 })
          : undefined,
      ),
      `${PATH}?folder=dw/core/model`,
    );

    fireEvent.click(await screen.findByRole("button", { name: "fact_sales" }));
    openMenu(await screen.findByRole("button", { name: "More actions" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Edit table" }));
    const form = await screen.findByRole("form", { name: "Edit fact_sales" });
    fireEvent.change(within(form).getByLabelText(/^Description/), {
      target: { value: "Sales" },
    });
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(requests.find((r) => r.method === "PATCH")).toMatchObject({
      path: `${TABLES}/${SALES.id}`,
      body: {
        version: 1,
        name: "fact_sales",
        description: "Sales",
        grain: "One row per order line",
        fact_type: "transactional",
      },
    });
  });

  it("renames a column, sending only what changed", async () => {
    const requests = renderApp(
      backend("editor", [CUSTOMER], (r) =>
        r.method === "PATCH"
          ? json({ ...KEY, name: "customer_key", version: 2 })
          : r.path.endsWith("/edit-impact")
            ? json({ items: [] })
            : undefined,
      ),
      `${PATH}?folder=dw/core/model`,
    );

    fireEvent.click(await screen.findByRole("button", { name: "dim_customer" }));
    const details = await screen.findByRole("region", { name: "Table dim_customer" });
    fireEvent.click(within(details).getByRole("button", { name: "Edit dim_customer_key" }));
    const form = await screen.findByRole("form", { name: "Edit dim_customer_key" });
    fireEvent.change(within(form).getByLabelText("Name"), {
      target: { value: "customer_key" },
    });
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    const patch = requests.find((r) => r.method === "PATCH");
    expect(patch?.path).toBe(`${TABLES}/${CUSTOMER.id}/columns/${KEY.id}`);
    expect(patch?.body).toEqual({ version: 1, name: "customer_key" });
  });

  it("renames a table from its menu", async () => {
    const requests = renderApp(
      backend("editor", [SALES], (r) =>
        r.method === "PATCH"
          ? json({ ...SALES, name: "fact_order", version: 2 })
          : r.path.endsWith("/edit-impact")
            ? json({ items: [] })
            : undefined,
      ),
      `${PATH}?folder=dw/core/model`,
    );

    fireEvent.click(await screen.findByRole("button", { name: "fact_sales" }));
    openMenu(await screen.findByRole("button", { name: "More actions" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Edit table" }));
    const form = await screen.findByRole("form", { name: "Edit fact_sales" });
    fireEvent.change(within(form).getByLabelText("Name"), { target: { value: "fact_order" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(requests.find((r) => r.method === "POST")?.body).toEqual({ name: "fact_order" });
    expect(requests.find((r) => r.method === "PATCH")?.body).toMatchObject({
      name: "fact_order",
    });
  });

  it("offers a reload when someone else changed the table", async () => {
    renderApp(
      backend("editor", [SALES], (r) =>
        r.method === "PATCH"
          ? apiError(409, "version_conflict", "Someone else changed this.")
          : undefined,
      ),
      `${PATH}?folder=dw/core/model`,
    );

    fireEvent.click(await screen.findByRole("button", { name: "fact_sales" }));
    openMenu(await screen.findByRole("button", { name: "More actions" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Edit table" }));
    const form = await screen.findByRole("form", { name: "Edit fact_sales" });
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));

    expect(await within(form).findByRole("alert")).toHaveTextContent(
      "Someone else changed",
    );
    expect(
      within(form).getByRole("button", { name: "Reload" }),
    ).toBeInTheDocument();
  });
});

describe("confirming an edit that reaches downstream", () => {
  const REACHED = [
    {
      layer: "mart",
      action: "rename",
      object_type: "dw_column",
      object_id: "d0000000-0000-4000-8000-000000000011",
      label: "mart.dim_customer.customer_key",
      reason: "direct copy: renamed to customer_key",
    },
    {
      layer: "mart",
      action: "needs_review",
      object_type: "dw_column",
      object_id: "d0000000-0000-4000-8000-000000000012",
      label: "mart.dim_customer.net_amount",
      reason:
        "Kept as it is. Its mapping reads `amount`, which becomes decimal(14,2); check whether `net_amount`'s type should change too.",
    },
  ];

  function editKey(handle: (r: ApiRequest) => Response | undefined) {
    return renderApp(
      backend("editor", [CUSTOMER], (r) =>
        r.method === "PATCH" ? json({ ...KEY, name: "customer_key", version: 2 }) : handle(r),
      ),
      `${PATH}?folder=dw/core/model`,
    );
  }

  async function renameKey() {
    fireEvent.click(await screen.findByRole("button", { name: "dim_customer" }));
    const details = await screen.findByRole("region", {
      name: "Table dim_customer",
    });
    fireEvent.click(within(details).getByRole("button", { name: "Edit dim_customer_key" }));
    const form = await screen.findByRole("form", {
      name: "Edit dim_customer_key",
    });
    fireEvent.change(within(form).getByLabelText("Name"), {
      target: { value: "customer_key" },
    });
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));
    return form;
  }

  it("lists what saving also does, with Needs review, and saves only on Save change", async () => {
    const requests = editKey((r) =>
      r.method === "POST" && r.path === `${TABLES}/${CUSTOMER.id}/columns/${KEY.id}/edit-impact`
        ? json({ items: REACHED })
        : undefined,
    );

    await renameKey();
    const confirm = await screen.findByRole("dialog", {
      name: "Save this change?",
    });
    expect(confirm).toHaveTextContent("Saving this change also does this at once:");
    const list = within(confirm).getByLabelText("What the edit changes");
    expect(list).toHaveTextContent("Renamemart.dim_customer.customer_key");
    expect(list).toHaveTextContent("Needs reviewmart.dim_customer.net_amount");
    expect(list).toHaveTextContent("Kept as it is. Its mapping reads `amount`");
    expect(requests.find((r) => r.method === "POST")?.body).toEqual({
      name: "customer_key",
    });
    expect(requests.some((r) => r.method === "PATCH")).toBe(false);

    fireEvent.click(within(confirm).getByRole("button", { name: "Save change" }));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(requests.find((r) => r.method === "PATCH")?.body).toEqual({
      version: 1,
      name: "customer_key",
    });
  });

  it("saves nothing when the confirm is cancelled", async () => {
    const requests = editKey((r) =>
      r.path.endsWith("/edit-impact") ? json({ items: REACHED }) : undefined,
    );

    await renameKey();
    const confirm = await screen.findByRole("dialog", {
      name: "Save this change?",
    });
    fireEvent.click(within(confirm).getByRole("button", { name: "Cancel" }));

    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Save this change?" })).toBeNull(),
    );
    expect(requests.some((r) => r.method === "PATCH")).toBe(false);
    expect(screen.getByRole("form", { name: "Edit dim_customer_key" })).toBeInTheDocument();
  });

  it("saves at once when the preview lists nothing", async () => {
    const requests = editKey((r) =>
      r.path.endsWith("/edit-impact") ? json({ items: [] }) : undefined,
    );

    await renameKey();

    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(screen.queryByRole("dialog", { name: "Save this change?" })).toBeNull();
    expect(requests.some((r) => r.method === "PATCH")).toBe(true);
  });

  it("does not preview an edit that changes nothing structural", async () => {
    const requests = editKey(() => undefined);

    fireEvent.click(await screen.findByRole("button", { name: "dim_customer" }));
    const details = await screen.findByRole("region", {
      name: "Table dim_customer",
    });
    fireEvent.click(within(details).getByRole("button", { name: "Edit dim_customer_key" }));
    const form = await screen.findByRole("form", {
      name: "Edit dim_customer_key",
    });
    fireEvent.change(within(form).getByLabelText(/^Description/), {
      target: { value: "The key" },
    });
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(requests.some((r) => r.path.endsWith("/edit-impact"))).toBe(false);
  });

  it("confirms a table rename the same way", async () => {
    const requests = renderApp(
      backend("editor", [SALES], (r) =>
        r.method === "PATCH"
          ? json({ ...SALES, name: "fact_order", version: 2 })
          : r.path === `${TABLES}/${SALES.id}/edit-impact`
            ? json({ items: REACHED })
            : undefined,
      ),
      `${PATH}?folder=dw/core/model`,
    );

    fireEvent.click(await screen.findByRole("button", { name: "fact_sales" }));
    openMenu(await screen.findByRole("button", { name: "More actions" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Edit table" }));
    const form = await screen.findByRole("form", { name: "Edit fact_sales" });
    fireEvent.change(within(form).getByLabelText("Name"), {
      target: { value: "fact_order" },
    });
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));

    const confirm = await screen.findByRole("dialog", {
      name: "Save this change?",
    });
    expect(requests.some((r) => r.method === "PATCH")).toBe(false);
    fireEvent.click(within(confirm).getByRole("button", { name: "Save change" }));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
  });
});
