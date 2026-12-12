import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type {
  DwGenerationState,
  DwSuggestion,
  SkippedAction,
} from "../api/dwGeneration";
import type { DwTable, DwTableSummary } from "../api/dwModel";
import type { Notification } from "../api/notifications";
import type { Me } from "../api/queries";
import type { Workspace, WorkspaceRole } from "../api/workspaces";
import { notificationHref } from "../shell/NotificationBell";
import {
  json,
  renderApp,
  setCsrfCookie,
  type ApiRequest,
} from "../test/renderApp";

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
    permissions:
      role === "viewer"
        ? ["workspace.view"]
        : ["dw_schema.edit", "workspace.view"],
    status: "active",
    archived_at: null,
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
  kind: "change",
  overwrites: "You edited the description after the last run",
  position: 2,
  table_id: CUSTOMER.id,
  table_name: "dim_customer",
  table_exists: true,
  table_kind: "dimension",
  column_name: null,
  depends_on: [],
  changes: [
    {
      field: "description",
      current: "Customers, mine.",
      suggested: "A buyer.",
    },
  ],
};

function backend(
  role: WorkspaceRole,
  {
    suggestions = [],
    skipped = [],
    state = { job: null, blocked: null },
  }: {
    suggestions?: DwSuggestion[];
    skipped?: SkippedAction[];
    state?: DwGenerationState;
  } = {},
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
      case `GET /api/v1/workspaces/${WORKSPACE_ID}/members`:
        return json({ items: [] });
      case `GET ${DW}`:
        return json({
          set_up: true,
          version: 1,
          target_platform: "postgresql",
        });
      case `GET /api/v1/workspaces/${WORKSPACE_ID}/systems`:
        return json({ items: [], next_cursor: null });
      case `GET ${DW}/generation/core`:
      case `GET ${DW}/generation/mart`:
        return json(state);
      case `GET ${DW}/skipped-actions`:
        return json({ items: r.query.layer === "core" ? skipped : [] });
      case `GET ${DW}/suggestions`:
        return json({ items: r.query.layer === "core" ? suggestions : [] });
      case `GET ${DW}/tables`:
        return json({
          items: r.query.layer === "core" ? [summary(CUSTOMER)] : [],
        });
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

    expect(
      await screen.findByRole("heading", { name: "Core model" }),
    ).toBeInTheDocument();
    expect(
      await screen.findByText("1 table · 0 columns · PostgreSQL"),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("group", { name: "Conformed dimensions" }),
    ).toHaveTextContent("shared by two or more tables");
    expect(
      screen.getByRole("group", { name: "Waiting in Suggested" }),
    ).toHaveTextContent("no run yet");
    fireEvent.click(
      screen.getByRole("button", { name: "Generate Core layer" }),
    );

    await waitFor(() =>
      expect(
        requests.some(
          (r) => r.method === "POST" && r.path === `${DW}/generation/core`,
        ),
      ).toBe(true),
    );
  });

  it("keeps Generate Mart layer unavailable until Core has a fact", async () => {
    const requests = renderApp(
      backend("editor", { state: { job: null, blocked: "no_core_fact" } }),
      `${PATH}?folder=dw/mart/model`,
    );

    const button = await screen.findByRole("button", {
      name: "Generate Mart layer",
    });
    await waitFor(() =>
      expect(button).toHaveAttribute("aria-disabled", "true"),
    );
    fireEvent.click(button);
    expect(
      screen.getByRole("group", { name: "Core dimensions used" }),
    ).toHaveTextContent("referenced, not copied");
    expect(requests.some((r) => r.method === "POST")).toBe(false);
  });

  it("shows the running strip while a run goes", async () => {
    renderApp(
      backend("editor", {
        state: {
          blocked: null,
          job: {
            job_id: "j1",
            title: "Generate the Core layer",
            status: "running",
            error: null,
            suggestions: null,
            created_by: ADA.id,
            created_at: new Date().toISOString(),
            finished_at: null,
          },
        },
      }),
      `${PATH}?folder=dw/core/model`,
    );

    const strip = await screen.findByText(/Generating the Core layer/);
    expect(strip.closest("[role=status]")).toHaveTextContent("Started by you");
  });

  it("asks before a run replaces the suggestions still waiting", async () => {
    const requests = renderApp(
      backend("editor", { suggestions: [DIM] }),
      `${PATH}?folder=dw/core/model`,
    );

    fireEvent.click(
      await screen.findByRole("button", { name: "Generate Core layer" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Generate the Core layer again?",
    });
    expect(dialog).toHaveTextContent(
      "replace the 1 still waiting in Suggested",
    );
    expect(requests.some((r) => r.method === "POST")).toBe(false);
  });
});

describe("the explorer", () => {
  it("marks a table with suggestions waiting and the member's edits", async () => {
    renderApp(
      backend("editor", { suggestions: [CONFLICT] }),
      `${PATH}?folder=dw/core/model`,
    );

    const details = await screen.findByRole("region", {
      name: "Table dim_customer",
    });
    expect(details).toHaveTextContent("from stg_shop_sales_customers");
    expect(within(details).getAllByText("Edited").length).toBeGreaterThan(0);
    expect(
      screen.getAllByRole("img", { name: "Suggestions waiting" }).length,
    ).toBe(1);
    expect(screen.getAllByRole("img", { name: "Edited by you" }).length).toBe(
      1,
    );

    fireEvent.click(
      within(details).getByRole("button", { name: "1 suggested" }),
    );
    expect(
      await screen.findByRole("table", { name: "Suggested changes" }),
    ).toBeInTheDocument();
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
    const table = await screen.findByRole("table", {
      name: "Suggested changes",
    });
    // The group's header row names the table too; the suggestion's row comes after it.
    const fact = within(table).getAllByRole("row", { name: /fact_visits/ })[1]!;
    expect(fact).toHaveTextContent("Add");
    expect(fact).toHaveTextContent("dim_branch");
    expect(
      within(fact).getByRole("button", { name: "Accept" }),
    ).toHaveAttribute("aria-disabled", "true");
    const conflict = within(table).getAllByRole("row", {
      name: /dim_customer/,
    })[1]!;
    expect(conflict).toHaveTextContent("Change");
    expect(
      screen.queryByRole("button", { name: "Conflicts" }),
    ).not.toBeInTheDocument();
    fireEvent.click(conflict);
    expect(
      await screen.findByText("Your value · edited by you"),
    ).toBeInTheDocument();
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

    const table = await screen.findByRole("table", {
      name: "Suggested changes",
    });
    const dim = within(table).getAllByRole("row", { name: /dim_branch/ })[1]!;
    fireEvent.click(within(dim).getByRole("button", { name: "Reject" }));
    const dialog = await screen.findByRole("dialog", {
      name: /Reject core.dim_branch/,
    });
    expect(dialog).toHaveTextContent("Create core.fact_visits");
    fireEvent.click(
      within(dialog).getByRole("button", { name: "Reject 2 suggestions" }),
    );

    await waitFor(() =>
      expect(
        requests.some((r) => r.path === `${DW}/suggestions/s1/reject`),
      ).toBe(true),
    );
  });

  it("says so when nothing waits", async () => {
    renderApp(backend("editor"), `${PATH}?folder=dw/core/model&tab=suggested`);

    expect(
      await screen.findByText("No suggestions waiting"),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        /Press Generate Core layer\. The AI's design lands here/,
      ),
    ).toBeInTheDocument();
  });
});

const REMOVE: DwSuggestion = {
  ...base,
  id: "s4",
  kind: "remove",
  position: 3,
  table_id: "t-region",
  table_name: "dim_region",
  table_exists: true,
  table_kind: "dimension",
  column_name: null,
  depends_on: [],
  removal: {
    reason: "Region is an attribute of dim_branch.",
    also_removes: [
      "Column region_name",
      "Foreign key core.fact_sales.dim_region_key",
      "KPI link Deposits by region → core.dim_region.region_name",
    ],
  },
};

const STALE: DwSuggestion = {
  ...base,
  id: "s5",
  kind: "change",
  position: 4,
  table_id: CUSTOMER.id,
  table_name: "dim_customer",
  table_exists: true,
  table_kind: "dimension",
  column_name: "status",
  depends_on: [],
  changes: [{ field: "name", current: "status", suggested: "account_status" }],
  out_of_date:
    "You changed this column after the run (renamed it to acct_status).",
};

const RENAME: DwSuggestion = {
  ...base,
  id: "s6",
  kind: "change",
  position: 5,
  table_id: CUSTOMER.id,
  table_name: "dim_customer",
  table_exists: true,
  table_kind: "dimension",
  column_name: "status",
  column_id: "c-status",
  depends_on: [],
  changes: [{ field: "name", current: "status", suggested: "account_status" }],
};

const REACHED = [
  {
    layer: "mart",
    action: "rename",
    object_type: "dw_column",
    object_id: "d0000000-0000-4000-8000-000000000011",
    label: "mart.dim_customer.status",
    reason: "direct copy: renamed to account_status",
  },
];

describe("accepting a rename shows what it changes downstream", () => {
  const open = `${PATH}?folder=dw/core/model&tab=suggested`;
  const IMPACT = `${DW}/tables/${CUSTOMER.id}/columns/c-status/edit-impact`;

  function acceptRow(suggestion: DwSuggestion, items: unknown[]) {
    const requests = renderApp(
      backend("editor", { suggestions: [suggestion] }, (r) => {
        if (r.method === "POST" && r.path.endsWith("/edit-impact")) {
          return json({ items });
        }
        if (
          r.method === "POST" &&
          r.path === `${DW}/suggestions/${suggestion.id}/accept`
        ) {
          return new Response(null, { status: 204 });
        }
        return undefined;
      }),
      open,
    );
    return requests;
  }

  async function pressAccept() {
    const table = await screen.findByRole("table", {
      name: "Suggested changes",
    });
    const row = within(table).getAllByRole("row", { name: /status/ })[0]!;
    fireEvent.click(within(row).getByRole("button", { name: "Accept" }));
  }

  it("asks first, with the preview's items, and accepts on confirm", async () => {
    const requests = acceptRow(RENAME, REACHED);

    await pressAccept();
    const confirm = await screen.findByRole("dialog", {
      name: "Accept this change?",
    });
    expect(confirm).toHaveTextContent(
      "Accepting this change also does this at once:",
    );
    expect(
      within(confirm).getByLabelText("What the edit changes"),
    ).toHaveTextContent("mart.dim_customer.status");
    expect(requests.find((r) => r.path === IMPACT)?.body).toEqual({
      name: "account_status",
    });
    expect(requests.some((r) => r.path.endsWith("/accept"))).toBe(false);

    fireEvent.click(
      within(confirm).getByRole("button", { name: "Accept change" }),
    );
    await waitFor(() =>
      expect(
        requests.some((r) => r.path === `${DW}/suggestions/s6/accept`),
      ).toBe(true),
    );
  });

  it("leaves the suggestion waiting when the confirm is cancelled", async () => {
    const requests = acceptRow(RENAME, REACHED);

    await pressAccept();
    const confirm = await screen.findByRole("dialog", {
      name: "Accept this change?",
    });
    fireEvent.click(within(confirm).getByRole("button", { name: "Cancel" }));

    await waitFor(() =>
      expect(
        screen.queryByRole("dialog", { name: "Accept this change?" }),
      ).toBeNull(),
    );
    expect(requests.some((r) => r.path.endsWith("/accept"))).toBe(false);
  });

  it("accepts at once when the preview lists nothing", async () => {
    const requests = acceptRow(RENAME, []);

    await pressAccept();

    await waitFor(() =>
      expect(
        requests.some((r) => r.path === `${DW}/suggestions/s6/accept`),
      ).toBe(true),
    );
    expect(
      screen.queryByRole("dialog", { name: "Accept this change?" }),
    ).toBeNull();
  });

  it("makes no preview call for a description-only change", async () => {
    const requests = acceptRow(
      {
        ...RENAME,
        changes: [{ field: "description", current: "Old.", suggested: "New." }],
      },
      REACHED,
    );

    await pressAccept();

    await waitFor(() =>
      expect(
        requests.some((r) => r.path === `${DW}/suggestions/s6/accept`),
      ).toBe(true),
    );
    expect(requests.some((r) => r.path.endsWith("/edit-impact"))).toBe(false);
  });
});

const SKIPS: SkippedAction[] = [
  {
    action: "add_table",
    target: "core.fact_complaints",
    reason: "FK contact_key references core.dim_contact, which doesn't exist.",
    created_at: "2026-12-02T10:00:00Z",
  },
  {
    action: "add_index",
    target: "core.fact_complaints (contact_key)",
    reason: "Depends on a skipped action: add_table core.fact_complaints.",
    created_at: "2026-12-02T10:00:00Z",
  },
];

describe("the Suggested tab after a change-only run", () => {
  const open = `${PATH}?folder=dw/core/model&tab=suggested`;

  it("lists Skipped (N) collapsed at the top, and dismisses it for everyone", async () => {
    let dismissed = false;
    const requests = renderApp(
      backend("editor", { suggestions: [DIM], skipped: SKIPS }, (r) => {
        if (r.method === "POST" && r.path === `${DW}/skipped-actions/dismiss`) {
          dismissed = true;
          return new Response(null, { status: 204 });
        }
        if (r.path === `${DW}/skipped-actions` && dismissed) {
          return json({ items: [] });
        }
        return undefined;
      }),
      open,
    );

    const section = await screen.findByRole("region", { name: "Skipped" });
    const toggle = within(section).getByRole("button", {
      name: /Skipped \(2\)/,
    });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(
      within(section).queryByText("core.fact_complaints"),
    ).not.toBeInTheDocument();
    fireEvent.click(toggle);
    expect(
      within(section).getByText("core.fact_complaints"),
    ).toBeInTheDocument();
    expect(
      within(section).getByText(/Depends on a skipped action/),
    ).toBeInTheDocument();
    expect(
      within(section).queryByRole("button", { name: /Accept/ }),
    ).not.toBeInTheDocument();

    fireEvent.click(
      within(section).getByRole("button", { name: "Dismiss skipped" }),
    );
    await waitFor(() =>
      expect(
        screen.queryByRole("region", { name: "Skipped" }),
      ).not.toBeInTheDocument(),
    );
    expect(
      requests.some(
        (r) =>
          r.path === `${DW}/skipped-actions/dismiss` &&
          r.query.layer === "core",
      ),
    ).toBe(true);
  });

  it("hides Skipped when the run skipped nothing", async () => {
    renderApp(backend("editor", { suggestions: [DIM] }), open);

    await screen.findByRole("table", { name: "Suggested changes" });
    expect(
      screen.queryByRole("region", { name: "Skipped" }),
    ).not.toBeInTheDocument();
  });

  it("marks a change that overwrites a member's edit with ⚠, still acceptable", async () => {
    renderApp(backend("editor", { suggestions: [CONFLICT] }), open);

    const table = await screen.findByRole("table", {
      name: "Suggested changes",
    });
    const row = within(table).getAllByRole("row", { name: /dim_customer/ })[1]!;
    const warning = within(row).getByRole("button", {
      name: "You edited the description after the last run. Accepting overwrites it.",
    });
    fireEvent.focus(warning);
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      "You edited the description after the last run",
    );
    expect(
      within(row).getByRole("button", { name: "Accept" }),
    ).not.toHaveAttribute("aria-disabled");
  });

  it("shows a removal's reason and Also removes, accepted all at once", async () => {
    const requests = renderApp(
      backend("editor", { suggestions: [REMOVE] }, (r) =>
        r.method === "POST" && r.path === `${DW}/suggestions/s4/accept`
          ? new Response(null, { status: 204 })
          : undefined,
      ),
      open,
    );

    const table = await screen.findByRole("table", {
      name: "Suggested changes",
    });
    const row = within(table).getAllByRole("row", { name: /dim_region/ })[1]!;
    expect(row).toHaveTextContent("Remove");
    expect(row).toHaveTextContent("Why: Region is an attribute of dim_branch.");
    expect(row).toHaveTextContent("Also removes");
    // As the prototype groups them: FKs by name, the rest counted, KPI links by KPI.
    expect(
      within(row).getByText("fact_sales.dim_region_key (FK)"),
    ).toBeInTheDocument();
    expect(within(row).getByText("1 column")).toBeInTheDocument();
    expect(
      within(row).getByText("1 KPI link: Deposits by region"),
    ).toBeInTheDocument();
    expect(row).toHaveTextContent("The table goes to the Deleted list");
    fireEvent.click(within(row).getByRole("button", { name: "Accept all 4" }));

    await waitFor(() =>
      expect(
        requests.some((r) => r.path === `${DW}/suggestions/s4/accept`),
      ).toBe(true),
    );
  });

  it("shows an Out of date row's reason with only Reject", async () => {
    renderApp(backend("editor", { suggestions: [STALE] }), open);

    const table = await screen.findByRole("table", {
      name: "Suggested changes",
    });
    const row = within(table).getAllByRole("row", { name: /status/ })[0]!;
    expect(row).toHaveTextContent("Out of date");
    expect(row).toHaveTextContent("renamed it to acct_status");
    expect(
      within(row).queryByRole("button", { name: /Accept/ }),
    ).not.toBeInTheDocument();
    expect(
      within(row).getByRole("button", { name: "Reject" }),
    ).toBeInTheDocument();
  });

  it("names a merged rename and change Rename + Change", async () => {
    const merged: DwSuggestion = {
      ...STALE,
      out_of_date: null,
      changes: [
        ...STALE.changes,
        { field: "description", current: "", suggested: "Its status." },
      ],
    };
    renderApp(backend("editor", { suggestions: [merged] }), open);

    const table = await screen.findByRole("table", {
      name: "Suggested changes",
    });
    expect(
      within(table).getAllByRole("row", { name: /status/ })[0],
    ).toHaveTextContent("Rename + Change");
  });

  it("ends a run's status line with its outcome", async () => {
    renderApp(
      backend("editor", {
        state: {
          blocked: null,
          job: {
            job_id: "j-outcome",
            title: "Generate the Core layer",
            status: "succeeded",
            error: null,
            suggestions: 0,
            skipped: 0,
            outcome:
              "No changes suggested. 2 KPIs not covered: Churn, Deposits",
            created_by: ADA.id,
            created_at: "2026-12-02T10:00:00Z",
            finished_at: "2026-12-02T10:04:00Z",
          },
        },
      }),
      `${PATH}?folder=dw/core/model`,
    );

    expect(
      await screen.findByText(
        "No changes suggested. 2 KPIs not covered: Churn, Deposits",
      ),
    ).toBeInTheDocument();
  });

  it("ends a run with suggestions with the KPIs not covered", async () => {
    renderApp(
      backend("editor", {
        suggestions: [DIM],
        state: {
          blocked: null,
          job: {
            job_id: "j-kpis",
            title: "Generate the Core layer",
            status: "succeeded",
            error: null,
            suggestions: 1,
            skipped: 2,
            outcome: "1 suggestion, 2 skipped. 1 KPI not covered: Churn",
            created_by: ADA.id,
            created_at: "2026-12-02T10:00:00Z",
            finished_at: "2026-12-02T10:04:00Z",
          },
        },
      }),
      `${PATH}?folder=dw/core/model`,
    );

    const strip = await screen.findByText(/1 KPI not covered: Churn/);
    expect(strip).toHaveTextContent("1 suggestion, 2 skipped.");
    expect(strip).not.toHaveTextContent("No changes suggested");
    const status = strip.closest("[role=status]")!;
    expect(status).toHaveTextContent("Core generation finished");
    expect(status).toHaveTextContent("Churn · 4 min");
  });

  it("filters Removals, and has no Conflicts filter", async () => {
    renderApp(backend("editor", { suggestions: [DIM, REMOVE] }), open);

    const table = await screen.findByRole("table", {
      name: "Suggested changes",
    });
    const show = screen.getByRole("group", { name: "Show" });
    expect(
      within(show).queryByRole("button", { name: /Conflicts/ }),
    ).not.toBeInTheDocument();
    fireEvent.click(within(show).getByRole("button", { name: /Removals/ }));
    expect(
      within(table).queryAllByRole("row", { name: /core.dim_branch/ }),
    ).toHaveLength(0);
    expect(
      within(table).getAllByRole("row", { name: /dim_region/ }).length,
    ).toBeGreaterThan(0);
  });

  it("keeps Skipped after a reject or an accept", async () => {
    const requests = renderApp(
      backend("editor", { suggestions: [DIM, REMOVE], skipped: SKIPS }, (r) =>
        r.method === "POST" && r.path === `${DW}/suggestions/s1/reject`
          ? json({ removed: ["s1"] })
          : r.method === "POST" && r.path === `${DW}/suggestions/s4/accept`
            ? new Response(null, { status: 204 })
            : undefined,
      ),
      open,
    );

    const table = await screen.findByRole("table", {
      name: "Suggested changes",
    });
    await screen.findByRole("region", { name: "Skipped" });
    const dim = within(table).getAllByRole("row", { name: /dim_branch/ })[1]!;
    fireEvent.click(within(dim).getByRole("button", { name: "Reject" }));
    await waitFor(() =>
      expect(
        requests.some((r) => r.path === `${DW}/suggestions/s1/reject`),
      ).toBe(true),
    );
    expect(screen.getByRole("region", { name: "Skipped" })).toBeInTheDocument();

    const region = within(table).getAllByRole("row", {
      name: /dim_region/,
    })[1]!;
    fireEvent.click(
      within(region).getByRole("button", { name: "Accept all 4" }),
    );
    await waitFor(() =>
      expect(
        requests.some((r) => r.path === `${DW}/suggestions/s4/accept`),
      ).toBe(true),
    );
    expect(screen.getByRole("region", { name: "Skipped" })).toBeInTheDocument();
  });

  it("has no Regenerate this table", async () => {
    renderApp(
      backend("editor", { suggestions: [CONFLICT] }),
      `${PATH}?folder=dw/core/model`,
    );

    await screen.findByRole("region", { name: "Table dim_customer" });
    expect(screen.queryByText(/Regenerate this table/)).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Regenerate/ }),
    ).not.toBeInTheDocument();
  });
});

describe("where a notification leads", () => {
  const note = (ref_type: string, ref_id: string | null = "x") =>
    ({ ref_type, ref_id }) as Notification;

  it("opens a Layer's Suggested tab, or the table whose mapping changed", () => {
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

  it("opens Staging > Mappings > Source changes for a Snapshot's source changes", () => {
    expect(notificationHref(note("staging_source_changes", "s1"), "w")).toBe(
      "/workspaces/w?folder=dw/staging/mappings&tab=source-changes",
    );
  });
});
