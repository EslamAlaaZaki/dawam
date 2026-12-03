import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { DwGenerationState, DwSuggestion } from "../api/dwGeneration";
import type { DwTable, DwTableSummary } from "../api/dwModel";
import type { Notification } from "../api/notifications";
import type { Me } from "../api/queries";
import type { Workspace, WorkspaceRole } from "../api/workspaces";
import { notificationHref } from "../shell/NotificationBell";
import { json, renderApp, setCsrfCookie, type ApiRequest } from "../test/renderApp";

const WORKSPACE_ID = "11111111-1111-4111-8111-111111111111";
const PATH = `/workspaces/${WORKSPACE_ID}`;
const DW = `/api/v1/workspaces/${WORKSPACE_ID}/data-warehouse`;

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
    permissions: role === "viewer" ? ["workspace.view"] : ["dw_schema.edit", "workspace.view"],
    status: "active",
    archived_at: null,
    require_distinct_approver: false,
    version: 1,
    created_at: "2026-01-05T09:00:00Z",
    updated_at: "2026-01-05T09:00:00Z",
  };
}

const CUSTOMER: DwTable = {
  id: "a0000000-0000-4000-8000-000000000002",
  layer: "core",
  name: "dim_customer",
  kind: "dimension",
  fact_type: null,
  grain: null,
  is_aggregate: false,
  scd_type: 2,
  is_conformed: false,
  unknown_member: { surrogate_key: -1, defaults: {} },
  description: "One row per customer version.",
  columns: [],
  created_at: "2026-01-05T09:00:00Z",
  updated_at: "2026-01-05T09:00:00Z",
  version: 1,
  naming_violations: [],
  review_flags: [],
  status: "present",
  edited_fields: ["description"],
  source_tables: ["stg_shop_sales_customers"],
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
    status: "present",
    measure_count: 0,
    fk_count: 0,
    references: [],
    edited: true,
    index_count: 0,
  };
}

const base = {
  layer: "core" as const,
  object_layer: "core" as const,
  job_id: "b0000000-0000-4000-8000-000000000001",
  created_at: "2026-12-02T10:00:00Z",
  table: null,
  column: null,
  changes: [],
};

const DIM: DwSuggestion = {
  ...base,
  id: "s1",
  kind: "table",
  position: 0,
  table_id: "t-dim",
  table_name: "dim_branch",
  table_exists: false,
  table_kind: "dimension",
  column_name: null,
  depends_on: [],
  table: {
    kind: "dimension",
    name: "dim_branch",
    description: "One row per branch.",
    grain: null,
    fact_type: null,
    scd_type: 1,
    is_aggregate: false,
    columns: [
      {
        name: "dim_branch_key",
        data_type: { type: "bigint" },
        role: "sk",
        additivity: null,
        references: null,
        role_name: null,
        lookup: [],
        as_of: null,
        dawam: true,
      },
      {
        name: "branch_code",
        data_type: { type: "string", length: 10 },
        role: "nk",
        additivity: null,
        references: null,
        role_name: null,
        lookup: [],
        as_of: null,
        dawam: false,
      },
    ],
  },
};

const FACT: DwSuggestion = {
  ...base,
  id: "s2",
  kind: "table",
  position: 1,
  table_id: "t-fact",
  table_name: "fact_visits",
  table_exists: false,
  table_kind: "fact",
  column_name: null,
  depends_on: ["s1"],
  table: {
    kind: "fact",
    name: "fact_visits",
    description: "",
    grain: "One row per visit.",
    fact_type: "transactional",
    scd_type: null,
    is_aggregate: false,
    columns: [],
  },
};

const CONFLICT: DwSuggestion = {
  ...base,
  id: "s3",
  kind: "conflict",
  position: 2,
  table_id: CUSTOMER.id,
  table_name: "dim_customer",
  table_exists: true,
  table_kind: "dimension",
  column_name: null,
  depends_on: [],
  changes: [{ field: "description", current: "Customers, mine.", suggested: "A buyer." }],
};

function backend(
  role: WorkspaceRole,
  {
    suggestions = [],
    state = { job: null, blocked: null },
  }: { suggestions?: DwSuggestion[]; state?: DwGenerationState } = {},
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
        return json(workspace(role));
      case `GET /api/v1/workspaces/${WORKSPACE_ID}/progress`:
        return json({ source_analysis: [], kpis: { status: "not_started" }, dw_modeling: [] });
      case `GET /api/v1/workspaces/${WORKSPACE_ID}/members`:
        return json({ items: [] });
      case `GET ${DW}`:
        return json({ set_up: true, version: 1, target_platform: "postgresql" });
      case `GET /api/v1/workspaces/${WORKSPACE_ID}/systems`:
        return json({ items: [], next_cursor: null });
      case `GET ${DW}/generation/core`:
      case `GET ${DW}/generation/mart`:
        return json(state);
      case `GET ${DW}/suggestions`:
        return json({ items: r.query.layer === "core" ? suggestions : [] });
      case `GET ${DW}/tables`:
        return json({ items: r.query.layer === "core" ? [summary(CUSTOMER)] : [] });
      case `GET ${DW}/tables/${CUSTOMER.id}`:
        return json(CUSTOMER);
    }
    return undefined;
  };
}

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

describe("the Model page header", () => {
  it("shows the facts line, the stat cards and Generate Core layer", async () => {
    const requests = renderApp(
      backend("editor", {}, (r) =>
        r.method === "POST" && r.path === `${DW}/generation/core`
          ? json(
              {
                job_id: "j1",
                title: "Generate the Core layer",
                status: "queued",
                error: null,
                suggestions: null,
                table: null,
                created_by: ADA.id,
                created_at: "2026-12-02T10:00:00Z",
                finished_at: null,
              },
              202,
            )
          : undefined,
      ),
      `${PATH}?folder=dw/core/model`,
    );

    expect(await screen.findByRole("heading", { name: "Core model" })).toBeInTheDocument();
    expect(await screen.findByText("1 table · 0 columns · PostgreSQL")).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Conformed dimensions" })).toHaveTextContent(
      "shared by two or more tables",
    );
    expect(screen.getByRole("group", { name: "Waiting in Suggested" })).toHaveTextContent(
      "no run yet",
    );
    fireEvent.click(screen.getByRole("button", { name: "Generate Core layer" }));

    await waitFor(() =>
      expect(requests.some((r) => r.method === "POST" && r.path === `${DW}/generation/core`)).toBe(
        true,
      ),
    );
  });

  it("keeps Generate Mart layer unavailable until Core has a fact", async () => {
    const requests = renderApp(
      backend("editor", { state: { job: null, blocked: "no_core_fact" } }),
      `${PATH}?folder=dw/mart/model`,
    );

    const button = await screen.findByRole("button", { name: "Generate Mart layer" });
    await waitFor(() => expect(button).toHaveAttribute("aria-disabled", "true"));
    fireEvent.click(button);
    expect(screen.getByRole("group", { name: "Core dimensions used" })).toHaveTextContent(
      "referenced, not copied",
    );
    expect(requests.some((r) => r.method === "POST")).toBe(false);
  });

  it("shows the running strip while a run goes", async () => {
    renderApp(
      backend("editor", {
        state: {
          blocked: null,
          job: {
            job_id: "j1",
            title: "Regenerate core.dim_customer",
            status: "running",
            error: null,
            suggestions: null,
            table: "core.dim_customer",
            created_by: ADA.id,
            created_at: new Date().toISOString(),
            finished_at: null,
          },
        },
      }),
      `${PATH}?folder=dw/core/model`,
    );

    const strip = await screen.findByText(/Regenerating/);
    expect(strip.closest("[role=status]")).toHaveTextContent("core.dim_customer");
    expect(strip.closest("[role=status]")).toHaveTextContent("Started by you");
  });

  it("asks before a run replaces the suggestions still waiting", async () => {
    const requests = renderApp(backend("editor", { suggestions: [DIM] }), `${PATH}?folder=dw/core/model`);

    fireEvent.click(await screen.findByRole("button", { name: "Generate Core layer" }));
    const dialog = await screen.findByRole("dialog", { name: "Generate the Core layer again?" });
    expect(dialog).toHaveTextContent("replace the 1 still waiting in Suggested");
    expect(requests.some((r) => r.method === "POST")).toBe(false);
  });
});

describe("the explorer", () => {
  it("marks a table with suggestions waiting and the member's edits", async () => {
    renderApp(backend("editor", { suggestions: [CONFLICT] }), `${PATH}?folder=dw/core/model`);

    const details = await screen.findByRole("region", { name: "Table dim_customer" });
    expect(details).toHaveTextContent("from stg_shop_sales_customers");
    expect(within(details).getAllByText("Edited").length).toBeGreaterThan(0);
    expect(screen.getAllByRole("img", { name: "Suggestions waiting" }).length).toBe(1);
    expect(screen.getAllByRole("img", { name: "Edited by you" }).length).toBe(1);

    fireEvent.click(within(details).getByRole("button", { name: "1 suggested" }));
    expect(await screen.findByRole("table", { name: "Suggested changes" })).toBeInTheDocument();
  });
});

describe("the Suggested tab", () => {
  it("lists one row per change with its badge, and blocks what needs a pending row", async () => {
    renderApp(
      backend("editor", { suggestions: [DIM, FACT, CONFLICT] }),
      `${PATH}?folder=dw/core/model&tab=suggested`,
    );

    const tab = await screen.findByRole("tab", { name: /Suggested/ });
    expect(tab).toHaveTextContent("3");
    const table = await screen.findByRole("table", { name: "Suggested changes" });
    // The group's header row names the table too; the suggestion's row comes after it.
    const fact = within(table).getAllByRole("row", { name: /fact_visits/ })[1]!;
    expect(fact).toHaveTextContent("New table");
    expect(fact).toHaveTextContent("dim_branch");
    expect(within(fact).getByRole("button", { name: "Accept" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    const conflict = within(table).getByRole("row", { name: /You edited this/ });
    expect(conflict).toHaveTextContent("Conflict");
    fireEvent.click(conflict);
    expect(await screen.findByText("Your value · edited by you")).toBeInTheDocument();
    expect(screen.getByText("The AI suggests")).toBeInTheDocument();
  });

  it("rejects a row with those that need it, after a confirmation", async () => {
    const requests = renderApp(
      backend("editor", { suggestions: [DIM, FACT] }, (r) =>
        r.method === "POST" && r.path === `${DW}/suggestions/s1/reject`
          ? json({ removed: ["s1", "s2"] })
          : undefined,
      ),
      `${PATH}?folder=dw/core/model&tab=suggested`,
    );

    const table = await screen.findByRole("table", { name: "Suggested changes" });
    const dim = within(table).getAllByRole("row", { name: /dim_branch/ })[1]!;
    fireEvent.click(within(dim).getByRole("button", { name: "Reject" }));
    const dialog = await screen.findByRole("dialog", { name: /Reject core.dim_branch/ });
    expect(dialog).toHaveTextContent("Create core.fact_visits");
    fireEvent.click(within(dialog).getByRole("button", { name: "Reject 2 suggestions" }));

    await waitFor(() =>
      expect(requests.some((r) => r.path === `${DW}/suggestions/s1/reject`)).toBe(true),
    );
  });

  it("says so when nothing waits", async () => {
    renderApp(backend("editor"), `${PATH}?folder=dw/core/model&tab=suggested`);

    expect(await screen.findByText("No suggestions waiting")).toBeInTheDocument();
    expect(
      screen.getByText(/Press Generate Core layer\. The AI's design lands here/),
    ).toBeInTheDocument();
  });
});

describe("where a notification leads", () => {
  const note = (ref_type: string, ref_id: string | null = "x") =>
    ({ ref_type, ref_id }) as Notification;

  it("opens a Layer's Suggested tab, or the table to regenerate", () => {
    expect(notificationHref(note("dw_mart_suggestions"), "w")).toBe(
      "/workspaces/w?folder=dw/mart/model&tab=suggested",
    );
    expect(notificationHref(note("mapping_mart_suggestions"), "w")).toBe(
      "/workspaces/w?folder=dw/mart/mappings&tab=suggested",
    );
    expect(notificationHref(note("core_table", "t1"), "w")).toBe(
      "/workspaces/w?folder=dw/core/model&table=t1",
    );
    expect(notificationHref(note("data_warehouse"), "w")).toBe(
      "/workspaces/w?folder=dw/core/model",
    );
  });
});
