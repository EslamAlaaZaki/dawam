import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import {
  json,
  renderApp,
  setCsrfCookie,
  type ApiRequest,
} from "../test/renderApp";
import { openMenu } from "../test/menus";

const WORKSPACE_ID = "11111111-1111-4111-8111-111111111111";
const API = `/api/v1/workspaces/${WORKSPACE_ID}`;
const PAGE = `/workspaces/${WORKSPACE_ID}?folder=dw/kpis`;

const ADA = {
  id: "8d6f1c1e-1f43-4c1b-9b8f-5a1f2b3c4d5e",
  email: "ada@example.com",
  display_name: "Ada Lovelace",
  system_role: "user",
  must_change_password: false,
};
const EDITOR = [
  "assistant.ask",
  "dw_schema.edit",
  "kpi.edit",
  "kpi.view_review",
  "workspace.view",
];

const KPI = (id: string, name: string, extra: object = {}) => ({
  id,
  workspace_id: WORKSPACE_ID,
  source_system_id: null,
  name,
  definition: "",
  formula_text: "",
  formula_sql: null,
  unit: "",
  aggregation: "",
  owner: "",
  refresh_frequency: "",
  targets: [],
  origin: "user",
  rationale: null,
  based_on: [],
  not_computable: false,
  not_computable_note: null,
  not_computable_reason: null,
  not_computable_tables: [],
  link_status: "not_linked",
  review_state: "live",
  decision: "added",
  decided_by: ADA.id,
  decided_at: "2026-01-05T09:00:00Z",
  link_count: 0,
  feasibility: null,
  version: 3,
  created_at: "2026-01-05T09:00:00Z",
  updated_at: "2026-01-05T09:00:00Z",
  ...extra,
});
const TOTAL = KPI("a0000000-0000-4000-8000-000000000001", "Total deposits");
const MIX = KPI("a0000000-0000-4000-8000-000000000002", "Loan mix");

const COLUMN = {
  dw_column_id: "c0000000-0000-4000-8000-000000000001",
  table_id: "d0000000-0000-4000-8000-000000000001",
  layer: "mart",
  table_name: "fact_deposit",
  column_name: "amount",
  role: "measure",
};
const SUGGESTION = (kpi: typeof TOTAL, extra: object = {}) => ({
  kpi_id: kpi.id,
  kpi_name: kpi.name,
  source_system_id: null,
  version: kpi.version,
  columns: [COLUMN],
  cannot_compute_note: null,
  cannot_compute_reason: null,
  staging_tables: [],
  current_columns: [],
  formula_sql: null,
  current_formula_sql: null,
  sql_fix_needed: false,
  stale: false,
  out_of_date: null,
  created_at: "2026-12-04T10:00:00Z",
  ...extra,
});
const JOB = (extra: object = {}) => ({
  job_id: "b0000000-0000-4000-8000-000000000001",
  status: "succeeded",
  error: null,
  scope: "all",
  kpi_id: null,
  linked: 1,
  cannot_compute: 1,
  skipped: 0,
  unchanged: 0,
  created_at: "2026-12-04T10:00:00Z",
  finished_at: "2026-12-04T10:01:00Z",
  ...extra,
});

type State = {
  job: object | null;
  suggestions: object[];
  empty?: boolean;
  systems?: object[];
  kpis?: object[];
  skipped?: object[];
  needsSqlFix?: number;
};

function backend(state: State, requests: ApiRequest[] = []) {
  return (r: ApiRequest) => {
    requests.push(r);
    switch (`${r.method} ${r.path}`) {
      case "GET /api/v1/me":
        return json(ADA);
      case `GET ${API}`:
        return json({
          id: WORKSPACE_ID,
          name: "Bank",
          description: "",
          domain: "",
          role: "editor",
          permissions: EDITOR,
          status: "active",
          archived_at: null,
          version: 1,
          created_at: "2026-01-05T09:00:00Z",
          updated_at: "2026-01-05T09:00:00Z",
        });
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
        return json({ items: state.systems ?? [], next_cursor: null });
      case `GET ${API}/data-warehouse/score`:
        return json({ message: "none" }, 404);
      case `GET ${API}/kpis`:
        return json({
          items: state.kpis ?? [TOTAL, MIX],
          next_cursor: null,
          rule_suggestions: [],
          rejected_rule_suggestions: [],
        });
      case `GET ${API}/kpis/linkable-columns`:
        return json({ items: state.empty ? [] : [COLUMN] });
      case `GET ${API}/kpi-auto-link`:
        return json({ job: state.job });
      case `GET ${API}/kpi-link-suggestions`:
        return json({ items: state.suggestions });
      case `GET ${API}/data-warehouse/skipped-actions`:
        return json({ items: state.skipped ?? [] });
      case `POST ${API}/data-warehouse/skipped-actions/dismiss`:
        state.skipped = [];
        return new Response(null, { status: 204 });
      case `POST ${API}/kpi-auto-link`:
        state.job = JOB({
          status: "running",
          linked: null,
          cannot_compute: null,
          skipped: null,
          ...(r.body && (r.body as { kpi_id?: string }).kpi_id
            ? { scope: "kpi", kpi_id: (r.body as { kpi_id: string }).kpi_id }
            : { scope: (r.body as { scope: string }).scope }),
        });
        return json(state.job, 202);
      case `POST ${API}/kpi-link-suggestions/accept-all`:
        state.suggestions = [];
        return json({
          accepted: 1,
          skipped: 0,
          needs_sql_fix: state.needsSqlFix ?? 0,
        });
    }
    if (r.method === "POST" && r.path.endsWith("/accept")) {
      state.suggestions = [];
      return new Response(null, { status: 204 });
    }
    if (r.method === "DELETE" && r.path.includes("/kpi-link-suggestions/")) {
      state.suggestions = [];
      return new Response(null, { status: 204 });
    }
    return undefined;
  };
}

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

const posts = (requests: ApiRequest[], path: string) =>
  requests.filter((r) => r.method === "POST" && r.path === `${API}/${path}`);

describe("Auto-link on the KPIs page", () => {
  it("starts an all job from the header, and a one-KPI job from a row without opening the panel", async () => {
    const requests: ApiRequest[] = [];
    renderApp(backend({ job: null, suggestions: [] }, requests), PAGE);

    fireEvent.click(
      await screen.findByRole("button", { name: "Auto-link KPIs" }),
    );
    await waitFor(() =>
      expect(posts(requests, "kpi-auto-link")).toHaveLength(1),
    );
    expect(posts(requests, "kpi-auto-link")[0]!.body).toEqual({ scope: "all" });
    expect(
      await screen.findByText("Auto-linking all 2 KPIs…"),
    ).toBeInTheDocument();
  });

  it("starts one KPI from its row and keeps the side panel closed", async () => {
    const requests: ApiRequest[] = [];
    renderApp(backend({ job: null, suggestions: [] }, requests), PAGE);

    const row = (await screen.findByText("Loan mix")).closest("tr")!;
    fireEvent.click(within(row).getByRole("button", { name: "Auto-link" }));

    await waitFor(() =>
      expect(posts(requests, "kpi-auto-link")).toHaveLength(1),
    );
    expect(posts(requests, "kpi-auto-link")[0]!.body).toEqual({
      kpi_id: MIX.id,
    });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(
      await screen.findByText("Auto-linking Loan mix…"),
    ).toBeInTheDocument();
  });

  it("disables every Auto-link button while a job runs, and before Core or Mart has tables", async () => {
    const running = JOB({ status: "running", scope: "kpi", kpi_id: MIX.id });
    renderApp(backend({ job: running, suggestions: [] }), PAGE);

    const row = (await screen.findByText("Total deposits")).closest("tr")!;
    await waitFor(() =>
      expect(
        within(row).getByRole("button", { name: "Auto-link" }),
      ).toBeDisabled(),
    );
    expect(
      screen.getByRole("button", { name: "Auto-link KPIs" }),
    ).toBeDisabled();
    const mine = (await screen.findByText("Loan mix")).closest("tr")!;
    expect(
      within(mine).getByRole("button", { name: "Auto-linking…" }),
    ).toBeDisabled();
  });

  it("is disabled until Core or Mart has tables", async () => {
    renderApp(backend({ job: null, suggestions: [], empty: true }), PAGE);

    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Auto-link KPIs" }),
      ).toBeDisabled(),
    );
  });

  it("reports an ended job and opens Link suggestions", async () => {
    renderApp(backend({ job: JOB(), suggestions: [SUGGESTION(TOTAL)] }), PAGE);

    expect(
      await screen.findByText(
        "Auto-link (all KPIs): 1 to review, 1 can't be computed, 0 skipped. Nothing changes until you accept.",
      ),
    ).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "Open Link suggestions" }),
    );
    expect(
      await screen.findByText(/1 suggestion from Auto-link/),
    ).toBeInTheDocument();
  });

  it("lists suggestions with Accept all, Accept and Reject, and Suggestion waiting opens the tab", async () => {
    const requests: ApiRequest[] = [];
    const state: State = {
      job: null,
      suggestions: [
        SUGGESTION(TOTAL),
        SUGGESTION(MIX, {
          columns: [],
          cannot_compute_note: "the write-off amount",
          cannot_compute_reason: "needs_redesign",
          staging_tables: ["stg_writeoffs"],
        }),
      ],
    };
    renderApp(backend(state, requests), PAGE);

    const row = (await screen.findByText("Total deposits")).closest("tr")!;
    fireEvent.click(
      within(row).getByRole("button", { name: "Suggestion waiting" }),
    );

    expect(
      await screen.findByText(
        "2 suggestions from Auto-link. Accepting saves the links and the Formula SQL together, or marks the KPI as not computable yet.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText("New links")).toBeInTheDocument();
    expect(screen.getByText("Can't compute")).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "Show details of Total deposits" }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Show details of Loan mix" }),
    );
    expect(screen.getByText("mart.fact_deposit.amount")).toBeInTheDocument();
    expect(screen.getByText("stg_writeoffs")).toBeInTheDocument();
    expect(screen.getAllByText("Needs redesign").length).toBeGreaterThan(0);
    fireEvent.click(screen.getAllByRole("button", { name: "Accept" })[0]!);
    await waitFor(() =>
      expect(
        requests.some(
          (r) => r.path === `${API}/kpi-link-suggestions/${TOTAL.id}/accept`,
        ),
      ).toBe(true),
    );
    expect(requests.find((r) => r.path.endsWith("/accept"))!.body).toEqual({
      version: 3,
    });
  });

  it("accepts all", async () => {
    const requests: ApiRequest[] = [];
    renderApp(
      backend({ job: null, suggestions: [SUGGESTION(TOTAL)] }, requests),
      `${PAGE}&tab=link-suggestions`,
    );

    fireEvent.click(await screen.findByRole("button", { name: "Accept all" }));

    await waitFor(() =>
      expect(posts(requests, "kpi-link-suggestions/accept-all")).toHaveLength(
        1,
      ),
    );
  });

  it("shows a Source System only its KPIs' suggestions, and accepts only those", async () => {
    const SYS = "33333333-3333-4333-8333-333333333333";
    const mine = KPI(TOTAL.id, TOTAL.name, { source_system_id: SYS });
    const requests: ApiRequest[] = [];
    renderApp(
      backend(
        {
          job: null,
          systems: [
            {
              id: SYS,
              workspace_id: WORKSPACE_ID,
              name: "Core Banking",
              code: "cbs",
            },
          ],
          kpis: [mine],
          suggestions: [
            SUGGESTION(mine, { source_system_id: SYS }),
            SUGGESTION(MIX),
          ],
        },
        requests,
      ),
      `/workspaces/${WORKSPACE_ID}?folder=systems/${SYS}/kpis&tab=link-suggestions`,
    );

    const list = await screen.findByRole("table", {
      name: "Link suggestions list",
    });
    expect(within(list).getByText("Total deposits")).toBeInTheDocument();
    expect(within(list).queryByText("Loan mix")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Accept all" }));
    await waitFor(() =>
      expect(
        posts(requests, "kpi-link-suggestions/accept-all")[0]?.query,
      ).toEqual({
        source_system_id: SYS,
      }),
    );
  });

  it("offers to delete a KPI the model can't compute", async () => {
    renderApp(
      backend({
        job: null,
        suggestions: [
          SUGGESTION(MIX, { columns: [], cannot_compute_note: "write-offs" }),
        ],
      }),
      `${PAGE}&tab=link-suggestions`,
    );

    fireEvent.click(
      await screen.findByRole("button", { name: "Delete Loan mix" }),
    );
    expect(await screen.findByText("Delete Loan mix?")).toBeInTheDocument();
  });

  it("shows an out of date suggestion with its reason and only Reject", async () => {
    renderApp(
      backend({
        job: null,
        suggestions: [
          SUGGESTION(TOTAL, {
            stale: true,
            out_of_date: "Column fact_deposit.amount was deleted.",
          }),
        ],
      }),
      `${PAGE}&tab=link-suggestions`,
    );

    fireEvent.click(
      await screen.findByRole("button", {
        name: "Show details of Total deposits",
      }),
    );
    expect(
      screen.getByText(
        "Column fact_deposit.amount was deleted. Reject it, or run Auto-link again.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText("Out of date")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Accept" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Edit" })).toBeNull();
    expect(screen.getByRole("button", { name: "Reject" })).toBeEnabled();
  });

  it("reports the skipped KPIs and the unchanged ones", async () => {
    renderApp(
      backend({
        job: JOB({ linked: 2, cannot_compute: 0, skipped: 3, unchanged: 1 }),
        suggestions: [],
      }),
      PAGE,
    );

    expect(
      await screen.findByText(
        "Auto-link (all KPIs): 2 to review, 0 can't be computed, 3 skipped. Nothing changes until you accept.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "1 KPI already fits: their links and Formula SQL stay. Skipped in Link suggestions lists why.",
      ),
    ).toBeInTheDocument();
  });

  it("lists the skipped KPIs collapsed, and the X dismisses them for everyone", async () => {
    const requests: ApiRequest[] = [];
    renderApp(
      backend(
        {
          job: JOB(),
          suggestions: [],
          skipped: [
            {
              action: "link_kpi",
              target: "Loan mix",
              reason: "The answer has neither columns nor a note.",
              created_at: "2026-12-04T10:01:00Z",
            },
          ],
        },
        requests,
      ),
      `${PAGE}&tab=link-suggestions`,
    );

    const section = await screen.findByRole("region", { name: "Skipped" });
    expect(within(section).getByText("Skipped (1)")).toBeInTheDocument();
    expect(within(section).queryByText("Loan mix")).toBeNull();
    fireEvent.click(
      within(section).getByRole("button", { name: /Skipped \(1\)/ }),
    );
    expect(within(section).getByText("Loan mix")).toBeInTheDocument();
    expect(
      within(section).getByText("The answer has neither columns nor a note."),
    ).toBeInTheDocument();
    const read = requests.find(
      (r) => r.path === `${API}/data-warehouse/skipped-actions`,
    )!;
    expect(read.query).toEqual({ source: "auto_link", layer: "kpi" });

    fireEvent.click(
      within(section).getByRole("button", { name: "Dismiss skipped" }),
    );

    await waitFor(() =>
      expect(screen.queryByRole("region", { name: "Skipped" })).toBeNull(),
    );
    expect(
      posts(requests, "data-warehouse/skipped-actions/dismiss"),
    ).toHaveLength(1);
  });

  it("lets a KPI with a stale suggestion start Auto-link again", async () => {
    renderApp(
      backend({ job: null, suggestions: [SUGGESTION(TOTAL, { stale: true })] }),
      PAGE,
    );

    const row = (await screen.findByText("Total deposits")).closest("tr")!;

    expect(
      within(row).getByRole("button", { name: "Auto-link" }),
    ).toBeEnabled();
    expect(
      within(row).queryByRole("button", { name: "Suggestion waiting" }),
    ).toBeNull();
  });

  it("reads a suggestion for a linked KPI as Change links, old to new", async () => {
    renderApp(
      backend({
        job: null,
        suggestions: [
          SUGGESTION(TOTAL, {
            current_columns: [
              {
                ...COLUMN,
                dw_column_id: "c0000000-0000-4000-8000-000000000009",
                layer: "core",
                column_name: "old_amount",
              },
            ],
          }),
        ],
      }),
      `${PAGE}&tab=link-suggestions`,
    );

    expect(await screen.findByText("Change links")).toBeInTheDocument();
    const row = screen.getByText("Total deposits").closest("tr")!;
    expect(within(row).getByText("+1 \u22121 columns")).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "Show details of Total deposits" }),
    );
    const diff = screen.getByLabelText("Links diff");
    expect(within(diff).getByText("core.fact_deposit.old_amount")).toHaveClass(
      "line-through",
    );
    expect(
      within(diff).getByText("mart.fact_deposit.amount"),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Accept" })).toBeEnabled();
  });

  it("runs a scope from the split button's menu", async () => {
    const requests: ApiRequest[] = [];
    const linked = KPI(TOTAL.id, TOTAL.name, { link_count: 1 });
    renderApp(
      backend({ job: null, suggestions: [], kpis: [linked, MIX] }, requests),
      PAGE,
    );

    openMenu(await screen.findByRole("button", { name: "Auto-link options" }));
    const item = await screen.findByRole("menuitem", {
      name: /KPIs without SQL/,
    });
    expect(item).toHaveTextContent("1");
    expect(
      screen.getByRole("menuitem", { name: /Unlinked KPIs/ }),
    ).toHaveTextContent("KPIs with no links and no can\u2019t-compute mark.");
    fireEvent.click(item);

    await waitFor(() =>
      expect(posts(requests, "kpi-auto-link")[0]?.body).toEqual({
        scope: "without_sql",
      }),
    );
    expect(
      await screen.findByText("Drafting Formula SQL for 1 KPI without SQL…"),
    ).toBeInTheDocument();
  });

  it("leaves the scope counts out on a Source System page, which lists only its KPIs", async () => {
    const SYS = "33333333-3333-4333-8333-333333333333";
    renderApp(
      backend({
        job: null,
        suggestions: [],
        systems: [
          {
            id: SYS,
            workspace_id: WORKSPACE_ID,
            name: "Core Banking",
            code: "cbs",
          },
        ],
        kpis: [KPI(TOTAL.id, TOTAL.name, { source_system_id: SYS })],
      }),
      `/workspaces/${WORKSPACE_ID}?folder=systems/${SYS}/kpis`,
    );

    openMenu(await screen.findByRole("button", { name: "Auto-link options" }));
    const item = await screen.findByRole("menuitem", { name: /All KPIs/ });
    expect(item).toHaveTextContent(
      /^All KPIsRe-checks every KPI: links, marks and Formula SQL. Slowest.$/,
    );
    fireEvent.click(item);
    expect(
      await screen.findByText("Auto-linking all KPIs…"),
    ).toBeInTheDocument();
  });

  it("shows Change SQL with the whole current SQL, then the whole proposed SQL", async () => {
    renderApp(
      backend({
        job: null,
        suggestions: [
          SUGGESTION(TOTAL, {
            current_columns: [COLUMN],
            formula_sql: "SELECT SUM(amount) AS total\nFROM mart.fact_deposit",
            current_formula_sql: "SELECT SUM(amount)\nFROM mart.fact_deposit",
          }),
        ],
      }),
      `${PAGE}&tab=link-suggestions`,
    );

    expect(await screen.findByText("Change SQL")).toBeInTheDocument();
    expect(screen.getByText("No change")).toBeInTheDocument();
    expect(screen.getByText("Changed")).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "Show details of Total deposits" }),
    );
    const lines = [...screen.getByLabelText("Formula SQL diff").children].map(
      (line) => line.textContent,
    );
    expect(lines).toEqual([
      "\u2212SELECT SUM(amount)",
      "\u2212FROM mart.fact_deposit",
      "+SELECT SUM(amount) AS total",
      "+FROM mart.fact_deposit",
    ]);
  });

  it("warns when the KPI's SQL reads the old columns, and Accept opens the editor", async () => {
    const requests: ApiRequest[] = [];
    renderApp(
      backend(
        {
          job: null,
          needsSqlFix: 1,
          suggestions: [
            SUGGESTION(TOTAL, {
              current_columns: [
                {
                  ...COLUMN,
                  dw_column_id: "c0000000-0000-4000-8000-000000000009",
                  column_name: "old_amount",
                },
              ],
              current_formula_sql:
                "SELECT SUM(old_amount) FROM mart.fact_deposit",
              sql_fix_needed: true,
            }),
          ],
        },
        requests,
      ),
      `${PAGE}&tab=link-suggestions`,
    );

    expect(await screen.findByText("Not drafted")).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "Show details of Total deposits" }),
    );
    expect(
      screen.getByText(
        "Your current Formula SQL reads the old columns; update it after accepting. Accept opens the editor.",
      ),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Accept all" }));
    expect(
      await screen.findByText(
        "1 suggestion accepted. 1 needs an SQL fix and stays.",
      ),
    ).toBeInTheDocument();
  });

  it("opens the editor from Accept for an SQL fix, and saves the links and SQL together", async () => {
    const requests: ApiRequest[] = [];
    const state: State = {
      job: null,
      kpis: [
        KPI(TOTAL.id, TOTAL.name, {
          link_count: 1,
          formula_sql: "SELECT SUM(old_amount) FROM mart.fact_deposit",
        }),
      ],
      suggestions: [
        SUGGESTION(TOTAL, {
          current_formula_sql: "SELECT SUM(old_amount) FROM mart.fact_deposit",
          sql_fix_needed: true,
        }),
      ],
    };
    const handle = backend(state, requests);
    renderApp((r: ApiRequest) => {
      if (r.path === `${API}/kpis/${TOTAL.id}/links`) {
        requests.push(r);
        return r.method === "PUT"
          ? json({ version: 4, items: [COLUMN], not_computable: false })
          : json({ version: 3, items: [], not_computable: false });
      }
      if (r.path === `${API}/kpis/${TOTAL.id}`) {
        return json(state.kpis![0]);
      }
      return handle(r);
    }, `${PAGE}&tab=link-suggestions`);

    fireEvent.click(await screen.findByRole("button", { name: "Accept" }));

    expect(
      await screen.findByText(
        "The current Formula SQL reads the old columns. Update it to read the new links before you save.",
      ),
    ).toBeInTheDocument();
    const box = screen.getByLabelText("Formula SQL");
    expect(box).toHaveValue("SELECT SUM(old_amount) FROM mart.fact_deposit");
    fireEvent.change(box, {
      target: { value: "SELECT SUM(amount) FROM mart.fact_deposit" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save links and SQL" }));

    await waitFor(() =>
      expect(requests.find((r) => r.method === "PUT")?.body).toMatchObject({
        dw_column_ids: [COLUMN.dw_column_id],
        formula_sql: "SELECT SUM(amount) FROM mart.fact_deposit",
      }),
    );
    expect(requests.some((r) => r.path.endsWith("/accept"))).toBe(false);
  });

  it("has an empty Link suggestions tab", async () => {
    renderApp(
      backend({ job: null, suggestions: [] }),
      `${PAGE}&tab=link-suggestions`,
    );

    expect(
      await screen.findByText(
        "Start Auto-link KPIs to have the AI suggest links and Formula SQL for your KPIs.",
      ),
    ).toBeInTheDocument();
  });
});
