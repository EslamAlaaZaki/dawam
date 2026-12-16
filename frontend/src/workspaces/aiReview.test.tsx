import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { json, renderApp, setCsrfCookie, type ApiRequest } from "../test/renderApp";
import { selectOption } from "../test/selectOption";

const WORKSPACE_ID = "11111111-1111-4111-8111-111111111111";
const API = `/api/v1/workspaces/${WORKSPACE_ID}`;
const PAGE = `/workspaces/${WORKSPACE_ID}?folder=dw/ai-review`;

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
  role: "editor",
  status: "active",
  archived_at: null,
  version: 1,
  created_at: "2026-01-05T09:00:00Z",
  updated_at: "2026-01-05T09:00:00Z",
};

const EDITOR = ["assistant.ask", "dw_schema.edit", "workspace.view"];
const VIEWER = ["assistant.ask", "workspace.view"];

const at = (iso: string) =>
  new Date(iso).toLocaleString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });

function finding(
  title: string,
  severity: "high" | "medium" | "low",
  area: "kpis" | "staging" | "core" | "mart",
  category: string,
  table: string | null = null,
) {
  return {
    id: `f-${title.toLowerCase().replace(/\W+/g, "-")}`,
    title,
    detail: `${title}: the detail.`,
    category,
    severity,
    area,
    table_id: table ? "c0000000-0000-4000-8000-000000000001" : null,
    table,
    suggestion: `Fix ${title}.`,
    dismissed: null as object | null,
  };
}

const LATEST = {
  id: "r1000000-0000-4000-8000-000000000001",
  area_scores: {
    kpis: { score: 58, reason: "2 of 9 KPIs can't be computed." },
    staging: { score: 86, reason: "One POS feed is loaded twice." },
    core: { score: 64, reason: "fact_sales mixes order lines and returns." },
    mart: { score: 71, reason: "Inventory doesn't use dim_store." },
  },
  score: 69,
  grade: "D",
  score_with_dismissed: null as number | null,
  findings: [
    finding("Grain mixes returns", "high", "core", "Ambiguous grain", "core.fact_sales"),
    finding("Churn can't be computed", "high", "kpis", "KPI can't be computed"),
    finding("dim_customer needs SCD2", "medium", "core", "SCD2 candidate", "core.dim_customer"),
    finding("dim_product needs SCD2", "medium", "core", "SCD2 candidate"),
    finding("Two POS feeds", "medium", "staging", "Redundant tables"),
    finding("dim_store manager", "low", "core", "SCD2 candidate"),
  ],
  tables_read: 31,
  kpis_read: 9,
  truncated: false,
  created_by: { user_id: ADA.id, display_name: "Eslam Zaki" },
  created_at: "2026-12-10T14:32:00Z",
};

const EARLIER = {
  ...LATEST,
  id: "r2000000-0000-4000-8000-000000000002",
  area_scores: {
    core: { score: 62, reason: "fact_sales grain is unclear." },
    mart: { score: 68, reason: "Inventory again." },
  },
  score: 65,
  grade: "D",
  findings: [finding("Older finding", "low", "mart", "Table design")],
  created_by: { user_id: ADA.id, display_name: "Sara Ali" },
  created_at: "2026-12-03T09:15:00Z",
};

const GRAIN_ID = LATEST.findings[0]!.id;

/** LATEST with "Grain mixes returns" dismissed by Ada (the signed-in user): Core and the total
 * rescored without it. */
const GRAIN_DISMISSED = {
  ...LATEST,
  area_scores: { ...LATEST.area_scores, core: { score: 70, reason: "Lost less." } },
  score: 72,
  grade: "C",
  score_with_dismissed: 69,
  findings: LATEST.findings.map((f) =>
    f.id === GRAIN_ID
      ? {
          ...f,
          dismissed: {
            by: { user_id: ADA.id, display_name: "Ada Lovelace" },
            at: "2026-12-10T15:00:00Z",
            reason: "Returns are their own lines.",
            earlier: false,
          },
        }
      : f,
  ),
};

interface State {
  items: object[];
  running_job_id?: string | null;
  last_failure_at?: string | null;
  last_failure_reason?: string | null;
  has_agent_model?: boolean;
}

function backend(
  state: State,
  options: { permissions?: string[]; status?: string } = {},
) {
  const permissions = options.permissions ?? EDITOR;
  return (r: ApiRequest) => {
    switch (`${r.method} ${r.path}`) {
      case "GET /api/v1/me":
        return json(ADA);
      case `GET ${API}`:
        return json({ ...WORKSPACE, status: options.status ?? "active", permissions });
      case `GET ${API}/members`:
        return json({ items: [] });
      case `GET ${API}/data-warehouse`:
        return json({ set_up: true, target_platform: "postgresql", version: 1 });
      case `GET ${API}/systems`:
        return json({ items: [], next_cursor: null });
      case `GET ${API}/jobs`:
        return json({ items: [] });
      case `GET ${API}/data-warehouse/evaluations`:
        return json({
          running_job_id: null,
          last_failure_at: null,
          last_failure_reason: null,
          has_agent_model: true,
          ...state,
        });
      case `POST ${API}/data-warehouse/evaluations`:
        state.running_job_id = "j1";
        return json({ job_id: "j1", title: "AI review: Data Warehouse", status: "queued" }, 202);
      case `POST ${API}/data-warehouse/evaluations/${LATEST.id}/findings/${GRAIN_ID}/dismiss`:
        state.items = [GRAIN_DISMISSED, ...state.items.slice(1)];
        return json(GRAIN_DISMISSED);
      case `POST ${API}/data-warehouse/evaluations/${LATEST.id}/findings/${GRAIN_ID}/restore`:
        state.items = [LATEST, ...state.items.slice(1)];
        return json(LATEST);
    }
    return undefined;
  };
}

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

const heading = () => screen.findByRole("heading", { name: /AI review/ });
const runButton = () => screen.queryByRole("button", { name: /Run AI review|Running AI review/ });
const tile = (name: string) => screen.getByRole("group", { name });
const rows = () =>
  within(screen.getByRole("list", { name: "Findings" })).getAllByRole("listitem").map((li) => li.getAttribute("aria-label"));

describe("the AI review page: the latest review", () => {
  it("shows the header, the meta line, the AI score and the four area tiles", async () => {
    renderApp(backend({ items: [LATEST, EARLIER] }), PAGE);

    expect(await heading()).toHaveTextContent(/^AI review\s*✦$/);
    expect(runButton()).toBeEnabled();
    const history = screen.getByRole("combobox", { name: "History" });
    fireEvent.click(history);
    expect(within(screen.getByRole("listbox")).getAllByRole("option").map((o) => o.textContent)).toEqual([
      `Latest · ${at(LATEST.created_at)}`,
      at(EARLIER.created_at),
    ]);
    fireEvent.keyDown(screen.getByRole("listbox"), { key: "Escape" });
    expect(
      screen.getByText(/^Reviewed/),
    ).toHaveTextContent(
      `Reviewed ${at(LATEST.created_at)} by Eslam Zaki · read 31 tables and 9 KPIs`,
    );
    expect(screen.getByText("AI score")).toBeInTheDocument();
    expect(screen.getByText("69")).toBeInTheDocument();
    expect(screen.getByText("Grade D")).toBeInTheDocument();
    expect(
      screen.getByText(/since the review before/),
    ).toHaveTextContent(
      "+4 since the review before. The average of the four areas, each worked out from its findings.",
    );
    expect(screen.queryByText(/Advice only/)).not.toBeInTheDocument();

    expect(within(tile("KPIs")).getByText("58")).toBeInTheDocument();
    expect(within(tile("KPIs")).getByText("2 of 9 KPIs can't be computed.")).toBeInTheDocument();
    const bar = (name: string) => tile(name).querySelector("[data-bar]");
    expect(bar("KPIs")).toHaveClass("bg-danger");
    expect(bar("KPIs")).toHaveStyle({ width: "58%" });
    expect(bar("Staging")).toHaveClass("bg-success");
    expect(bar("Core")).toHaveClass("bg-warning");
  });

  it("lists the findings high first, with the counts by severity", async () => {
    renderApp(backend({ items: [LATEST] }), PAGE);
    await heading();

    expect(screen.getByText("2 high")).toBeInTheDocument();
    expect(screen.getByText("3 medium")).toBeInTheDocument();
    expect(screen.getByText("1 low")).toBeInTheDocument();
    expect(screen.queryByText(/findings, high first/)).not.toBeInTheDocument();
    const grain = screen.getByRole("listitem", { name: "Grain mixes returns" });
    expect(within(grain).getByText("High")).toBeInTheDocument();
    expect(within(grain).getByText("Core")).toBeInTheDocument();
    expect(within(grain).getByText("Ambiguous grain")).toBeInTheDocument();
    expect(within(grain).getByText("core.fact_sales")).toHaveClass("font-mono");
    expect(within(grain).getByText("Fix Grain mixes returns.").parentElement).toHaveTextContent(
      "Suggestion: Fix Grain mixes returns.",
    );
    expect(within(grain).getByRole("button", { name: "Explain" })).toBeInTheDocument();
  });

  it("builds the category chips from the review's own categories, most frequent first", async () => {
    renderApp(backend({ items: [LATEST] }), PAGE);
    await heading();

    const categories = screen.getByRole("group", { name: "Category" });
    expect(within(categories).getAllByRole("button").map((b) => b.textContent)).toEqual([
      "All6",
      "SCD2 candidate3",
      "Ambiguous grain1",
      "KPI can't be computed1",
      "Redundant tables1",
    ]);
    expect(screen.queryByText(/Categories come from the AI/)).not.toBeInTheDocument();
  });

  it("filters by area and category, and clears the filters", async () => {
    renderApp(backend({ items: [LATEST] }), PAGE);
    await heading();

    const areas = screen.getByRole("group", { name: "Area" });
    fireEvent.click(within(areas).getByRole("button", { name: /^Core/ }));
    expect(within(areas).getByRole("button", { name: /^Core/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(rows()).toEqual([
      "Grain mixes returns",
      "dim_customer needs SCD2",
      "dim_product needs SCD2",
      "dim_store manager",
    ]);
    expect(screen.getByText("Showing 4 of 6 findings, high first.")).toBeInTheDocument();

    const categories = screen.getByRole("group", { name: "Category" });
    fireEvent.click(within(categories).getByRole("button", { name: /^SCD2 candidate/ }));
    expect(rows()).toEqual(["dim_customer needs SCD2", "dim_product needs SCD2", "dim_store manager"]);

    fireEvent.click(within(areas).getByRole("button", { name: /^Staging/ }));
    expect(screen.getByText("No findings match these filters.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(rows()).toHaveLength(6);
  });

  it("switches to an earlier review in History, and goes back to the latest", async () => {
    renderApp(backend({ items: [LATEST, EARLIER] }), PAGE);
    await heading();

    selectOption(screen.getByRole("combobox", { name: "History" }), at(EARLIER.created_at));

    expect(
      screen.getByText(/You're looking at an earlier review/),
    ).toHaveTextContent(`(${at(EARLIER.created_at)})`);
    expect(screen.getByText(/^Reviewed/)).toHaveTextContent("by Sara Ali");
    expect(within(tile("KPIs")).getByText("Not scored")).toBeInTheDocument();
    expect(screen.getByText("65")).toBeInTheDocument();
    expect(rows()).toEqual(["Older finding"]);

    fireEvent.click(screen.getByRole("button", { name: "Back to latest" }));
    expect(screen.queryByText(/You're looking at an earlier review/)).toBeNull();
    expect(screen.getByText("69")).toBeInTheDocument();
  });
});

describe("the AI review page: states", () => {
  it("offers Run AI review when no review ran yet, and shows the first one running", async () => {
    const state: State = { items: [] };
    const requests = renderApp(backend(state), PAGE);

    expect(await screen.findByText("No AI review yet")).toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: "History" })).toBeNull();
    const buttons = screen.getAllByRole("button", { name: "Run AI review" });
    expect(buttons).toHaveLength(2);
    fireEvent.click(buttons[1]!);

    await waitFor(() =>
      expect(requests.some((r) => r.method === "POST" && r.path.endsWith("/evaluations"))).toBe(
        true,
      ),
    );
    expect(await screen.findByText("The first AI review is running")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Running AI review…" })).toBeDisabled();
  });

  it("keeps the latest review on screen while a review runs", async () => {
    renderApp(backend({ items: [LATEST], running_job_id: "j1" }), PAGE);

    expect(await screen.findByRole("status")).toHaveTextContent(
      "AI review is running as a background job (see Jobs).",
    );
    expect(screen.getByRole("button", { name: "Running AI review…" })).toBeDisabled();
    expect(screen.getByText("69")).toBeInTheDocument();
  });

  it("says the last run failed, with See the job", async () => {
    renderApp(
      backend({
        items: [LATEST],
        last_failure_at: "2026-12-10T16:05:00Z",
        last_failure_reason: "The AI model didn't answer in time.",
      }),
      PAGE,
    );

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      `The last AI review failed on ${at("2026-12-10T16:05:00Z")}: The AI model didn't answer in time. The findings below are from the review before it.`,
    );
    fireEvent.click(within(alert).getByRole("button", { name: "See the job" }));
    expect(await screen.findByRole("region", { name: "Background jobs" })).toBeInTheDocument();
  });

  it("gives a viewer no Run button, the note, and still Explain", async () => {
    renderApp(backend({ items: [LATEST] }, { permissions: VIEWER }), PAGE);
    await heading();

    expect(runButton()).toBeNull();
    expect(
      screen.getByText(/Owners and editors can run an AI review/),
    ).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Explain" })).toHaveLength(6);
  });

  it("disables Run AI review without an agent model and explains why on focus", async () => {
    renderApp(backend({ items: [LATEST], has_agent_model: false }), PAGE);
    await heading();

    expect(runButton()).toBeDisabled();
    fireEvent.focus(runButton()!.parentElement!);
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      "AI is off: this Workspace has no agent model.",
    );
    expect(screen.queryByText(/An owner sets one in AI settings/)).not.toBeInTheDocument();
  });

  it("disables Run AI review in an archived Workspace, with a tooltip and the note", async () => {
    renderApp(backend({ items: [LATEST] }, { status: "archived" }), PAGE);
    await heading();

    expect(runButton()).toBeDisabled();
    expect(runButton()!.parentElement).toHaveAttribute("title", "This Workspace is archived");
    expect(screen.getByText(/This Workspace is archived: earlier reviews stay readable/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Explain" })).toBeNull();
  });
});

describe("the AI review page: dismissing findings", () => {
  const tab = (name: string) => screen.getByRole("tab", { name: new RegExp(`^${name}`) });

  it("dismisses a finding with a reason: it leaves the list and the score, and the card says so", async () => {
    const state: State = { items: [LATEST, EARLIER] };
    const requests = renderApp(backend(state), PAGE);
    await heading();
    expect(tab("Findings")).toHaveTextContent("Findings6");
    expect(tab("Dismissed")).toHaveTextContent("Dismissed0");
    expect(screen.queryByText(/Includes your edits/)).toBeNull();

    const grain = screen.getByRole("listitem", { name: "Grain mixes returns" });
    fireEvent.click(within(grain).getByRole("button", { name: "Dismiss" }));
    fireEvent.change(within(grain).getByLabelText("Why dismiss it? (optional)"), {
      target: { value: "Returns are their own lines." },
    });
    fireEvent.click(within(grain).getByRole("button", { name: "Dismiss finding" }));

    await waitFor(() => expect(tab("Findings")).toHaveTextContent("Findings5"));
    const sent = requests.find((r) => r.path.endsWith("/dismiss"));
    expect(sent?.body).toEqual({ reason: "Returns are their own lines." });
    expect(rows()).not.toContain("Grain mixes returns");
    expect(tab("Dismissed")).toHaveTextContent("Dismissed1");
    expect(screen.getByText("72")).toBeInTheDocument();
    expect(within(tile("Core")).getByText("70")).toBeInTheDocument();
    expect(screen.getByText(/Includes your edits/)).toHaveTextContent(
      "Includes your edits: 1 dismissed finding left out. With them the score would be 69.",
    );
    expect(screen.getByText("1 high")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "See dismissed" }));

    expect(tab("Dismissed")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText(/Dismissed findings don't count in the score/)).toBeInTheDocument();
    const gone = within(screen.getByRole("list", { name: "Dismissed findings" })).getByRole(
      "listitem",
      { name: "Grain mixes returns" },
    );
    expect(within(gone).getByText(/^Dismissed by/)).toHaveTextContent(
      `Dismissed by you · ${at("2026-12-10T15:00:00Z")}`,
    );
    expect(within(gone).getByText("Returns are their own lines.").parentElement).toHaveTextContent(
      "Reason: Returns are their own lines.",
    );
    expect(within(gone).queryByRole("button", { name: "Dismiss" })).toBeNull();
    expect(screen.getByText("1 high")).toBeInTheDocument();
    expect(screen.getByText("0 medium")).toBeInTheDocument();

    fireEvent.click(within(gone).getByRole("button", { name: "Restore" }));

    await waitFor(() => expect(tab("Dismissed")).toHaveTextContent("Dismissed0"));
    expect(requests.some((r) => r.path.endsWith("/restore"))).toBe(true);
    expect(screen.getByText("Nothing dismissed")).toBeInTheDocument();
    expect(screen.queryByText(/Includes your edits/)).toBeNull();
  });

  it("closes the dismiss box on Cancel without asking the server", async () => {
    const requests = renderApp(backend({ items: [LATEST] }), PAGE);
    await heading();

    const grain = screen.getByRole("listitem", { name: "Grain mixes returns" });
    fireEvent.click(within(grain).getByRole("button", { name: "Dismiss" }));
    fireEvent.click(within(grain).getByRole("button", { name: "Cancel" }));

    expect(within(grain).queryByLabelText("Why dismiss it? (optional)")).toBeNull();
    expect(within(grain).getByRole("button", { name: "Explain" })).toBeInTheDocument();
    expect(requests.some((r) => r.path.endsWith("/dismiss"))).toBe(false);
  });

  it("names a finding dismissed in an earlier review, and says when no reason was given", async () => {
    const carried = {
      ...GRAIN_DISMISSED,
      findings: GRAIN_DISMISSED.findings.map((f) =>
        f.id === GRAIN_ID
          ? {
              ...f,
              dismissed: {
                by: { user_id: "someone-else", display_name: "Sara Ali" },
                at: "2026-12-09T08:00:00Z",
                reason: null,
                earlier: true,
              },
            }
          : f,
      ),
    };
    renderApp(backend({ items: [carried] }), PAGE);
    await heading();

    fireEvent.mouseDown(tab("Dismissed"));

    const gone = screen.getByRole("listitem", { name: "Grain mixes returns" });
    expect(within(gone).getByText(/^Dismissed by/)).toHaveTextContent(
      `Dismissed by Sara Ali in an earlier review · ${at("2026-12-09T08:00:00Z")}`,
    );
    expect(within(gone).getByText("No reason given.")).toBeInTheDocument();
  });

  it("offers neither Dismiss nor Restore to a viewer or on an earlier review", async () => {
    renderApp(backend({ items: [GRAIN_DISMISSED] }, { permissions: VIEWER }), PAGE);
    await heading();

    expect(screen.queryByRole("button", { name: "Dismiss" })).toBeNull();
    fireEvent.mouseDown(tab("Dismissed"));
    expect(screen.queryByRole("button", { name: "Restore" })).toBeNull();
  });

  it("keeps an earlier review read-only", async () => {
    renderApp(backend({ items: [LATEST, { ...GRAIN_DISMISSED, id: "r3" }] }), PAGE);
    await heading();

    selectOption(screen.getByRole("combobox", { name: "History" }), at(GRAIN_DISMISSED.created_at));

    expect(screen.queryByRole("button", { name: "Dismiss" })).toBeNull();
    fireEvent.mouseDown(tab("Dismissed"));
    expect(screen.getByRole("listitem", { name: "Grain mixes returns" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Restore" })).toBeNull();
  });
});
