import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { currentLocation } from "../test/navigation";
import {
  json,
  renderApp,
  setCsrfCookie,
  type ApiRequest,
} from "../test/renderApp";

const WORKSPACE_ID = "11111111-1111-4111-8111-111111111111";
const API = `/api/v1/workspaces/${WORKSPACE_ID}`;
const core = `/workspaces/${WORKSPACE_ID}?folder=dw/core/checks`;
const mart = `/workspaces/${WORKSPACE_ID}?folder=dw/mart/checks`;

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

const EDITOR = [
  "assistant.ask",
  "dw_schema.edit",
  "change_set.review",
  "workspace.view",
];

const GRAIN = "c0000000-0000-4000-8000-000000000001";
const COMPLAINT = "c0000000-0000-4000-8000-000000000002";
const CHANNEL = "c0000000-0000-4000-8000-000000000003";
const TXN = "c0000000-0000-4000-8000-000000000004";
const BRANCH = "c0000000-0000-4000-8000-000000000005";

const at = (iso: string) =>
  new Date(iso).toLocaleString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
const clock = (iso: string) =>
  new Date(iso).toLocaleTimeString("en-GB", {
    hour: "2-digit",
    minute: "2-digit",
  });

function failure(
  code: string,
  severity: "error" | "warning" | "info",
  name: string,
  message: string,
  extra: object = {},
) {
  const id = (extra as { object_id?: string }).object_id ?? GRAIN;
  return {
    check_code: code,
    title: code,
    category: "x",
    severity,
    layer: "core",
    object_type: "table",
    object_id: id,
    table_id: id,
    object_name: name,
    message,
    fix_hint: "",
    link: `?table=${id}`,
    ...extra,
  };
}

const FAILURES = [
  // Deliberately out of order: the page puts errors first.
  failure("table_has_description", "info", "core.dim_x", "No description.", {
    object_id: BRANCH,
    table_id: BRANCH,
    link: `?table=${BRANCH}`,
  }),
  failure(
    "dimension_has_scd_type",
    "warning",
    "core.dim_branch",
    "No SCD type declared.",
    { object_id: BRANCH, table_id: BRANCH, link: `?table=${BRANCH}` },
  ),
  failure("fact_has_grain", "error", "core.fact_complaint", "No grain.", {
    object_id: COMPLAINT,
    table_id: COMPLAINT,
    link: `?table=${COMPLAINT}`,
  }),
  failure(
    "inputs_exist",
    "error",
    "core.fact_transaction.channel_key",
    "Input does not exist.",
    {
      object_type: "column",
      object_id: CHANNEL,
      table_id: TXN,
      link: `?table=${TXN}&column=${CHANNEL}`,
    },
  ),
  failure(
    "fact_has_dimension_fk",
    "error",
    "core.fact_complaint",
    "No dimension key.",
    {
      object_id: COMPLAINT,
      table_id: COMPLAINT,
      link: `?table=${COMPLAINT}`,
    },
  ),
  failure(
    "measure_has_additivity",
    "warning",
    "core.fact_transaction.running_balance",
    "Additivity not declared.",
    {
      object_type: "column",
      object_id: CHANNEL,
      table_id: TXN,
      link: `?table=${TXN}&column=${CHANNEL}`,
    },
  ),
];

function disabled(code = "no_deep_snowflake") {
  return {
    check_code: code,
    title: "No snowflaking deeper than one level",
    category: "Dimensional modeling",
    severity: "info",
    reason: "Kept for the regulator's branch hierarchy.",
    disabled_by: "Eslam Zaki",
    disabled_at: "2026-11-28T10:00:00Z",
  };
}

function layerScore(
  layer: string,
  value: number | null,
  tables: number,
  grade?: string,
) {
  return {
    layer,
    score: value,
    grade:
      value === null
        ? null
        : (grade ?? (value >= 90 ? "A" : value >= 80 ? "B" : "C")),
    scored: value !== null,
    table_count: tables,
  };
}

function score(
  layers: object[],
  failed: object[] = FAILURES,
  extra: object = {},
) {
  return {
    score: 80,
    grade: "C",
    capped: true,
    calculated_at: "2026-12-03T10:14:00Z",
    layers,
    tables: [],
    failed_checks: failed,
    checks_passed: 10,
    checks_failed: failed.length,
    disabled_checks: [],
    last_failure_at: null,
    ...extra,
  };
}

const CORE_SCORED = [
  layerScore("staging", 95, 2),
  layerScore("core", 85.1, 10, "C"),
  layerScore("mart", 96, 4),
];

function run(core: number | null, mart: number | null) {
  return {
    id: `d0000000-0000-4000-8000-${String(Math.round(core ?? 0)).padStart(12, "0")}`,
    score: 90,
    grade: "A",
    layers: [layerScore("core", core, 10), layerScore("mart", mart, 4)],
    created_at: "2026-11-29T09:00:00Z",
  };
}

const HISTORY = [
  [62, 70],
  [81, 75],
  [85.1, 90],
].map(([c, m]) => run(c!, m!));

function gate(layer: string, min: number, configured = true) {
  return {
    layer,
    min_score: min,
    configured,
    updated_by: null,
    updated_at: null,
  };
}

function approval(layer: string, status: string) {
  return {
    layer,
    status,
    approved_by: null,
    approved_at: null,
    last_editor_id: null,
    last_edited_at: null,
  };
}

interface Options {
  permissions?: string[];
  status?: string;
  gates?: object[];
  approvals?: object[];
  tables?: object;
}

function backend(current: object, options: Options = {}) {
  const permissions = options.permissions ?? ["workspace.view"];
  return (r: ApiRequest) => {
    switch (`${r.method} ${r.path}`) {
      case "GET /api/v1/me":
        return json(ADA);
      case `GET ${API}`:
        return json({
          ...WORKSPACE,
          status: options.status ?? "active",
          permissions,
          role: permissions.includes("dw_schema.edit") ? "editor" : "viewer",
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
        return json({ items: [], next_cursor: null });
      case `GET ${API}/data-warehouse/tables`:
        return json(
          options.tables ?? {
            items: [
              {
                id: TXN,
                name: "fact_transaction",
                kind: "fact",
                column_count: 100,
              },
              {
                id: COMPLAINT,
                name: "fact_complaint",
                kind: "fact",
                column_count: 12,
              },
            ],
          },
        );
      case `GET ${API}/data-warehouse/score`:
        return json(current);
      case `GET ${API}/data-warehouse/score/history`:
        return json({ items: HISTORY });
      case `GET ${API}/data-warehouse/score/gates`:
        return json({
          items: options.gates ?? [gate("core", 80), gate("mart", 80)],
        });
      case `GET ${API}/data-warehouse/approvals`:
        return json({
          items: options.approvals ?? [
            approval("core", "draft"),
            approval("mart", "draft"),
          ],
        });
      case `POST ${API}/data-warehouse/score/recalculate`:
        return json(current);
    }
    return undefined;
  };
}

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

const params = () =>
  new URL(currentLocation(), "http://x").searchParams as URLSearchParams;

describe("the Core Checks page: header and score", () => {
  it("shows the title, the grade, the description, the facts and the trend", async () => {
    renderApp(backend(score(CORE_SCORED)), core);

    const heading = await screen.findByRole("heading", { name: /Core checks/ });
    expect(heading).toHaveTextContent("Grade C");
    // 24 checks apply to Core (pii_in_mart is Mart only).
    expect(
      screen.getByText(
        "Core is scored by 24 fixed rules, not by AI. The score counts toward the Data Warehouse score and decides whether the Layer can be approved.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText(/10 tables · 112 columns/)).toHaveTextContent(
      `10 tables · 112 columns · Scored ${at("2026-12-03T10:14:00Z")}, updates after every change`,
    );
    expect(screen.getByText("Checks score")).toBeInTheDocument();
    expect(screen.getByText("85")).toBeInTheDocument();
    expect(
      screen.getByRole("img", { name: /^Core checks score over the last 3 runs/ }),
    ).toBeInTheDocument();
    expect(screen.getByText("Minimum 80")).toBeInTheDocument();
  });

  it("says the grade is capped while errors are unresolved", async () => {
    renderApp(backend(score(CORE_SCORED)), core);

    const note = (await screen.findByText("Capped at grade C")).parentElement;
    expect(note).toHaveTextContent(
      "Capped at grade C while 3 errors are unresolved.",
    );
  });

  it("gives the change since the last run when not capped", async () => {
    renderApp(backend(score(CORE_SCORED, [])), core);

    expect(
      await screen.findByText("Up 4 since the last run."),
    ).toBeInTheDocument();
  });

  it("leaves the minimum unlabelled when none is configured", async () => {
    renderApp(
      backend(score(CORE_SCORED, []), {
        gates: [gate("core", 0, false), gate("mart", 0, false)],
      }),
      core,
    );

    await screen.findByText("Checks score");
    expect(screen.queryByText(/^Minimum/)).toBeNull();
    expect(screen.getByLabelText("Approval")).toHaveTextContent(
      "Ready to approveNo errors",
    );
  });

  it("shows a failed run with Run checks in the header and no retry of its own", async () => {
    const requests = renderApp(
      backend(
        score(CORE_SCORED, FAILURES, {
          last_failure_at: "2026-12-03T10:16:00Z",
        }),
        { permissions: EDITOR },
      ),
      core,
    );

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      `The last run failed at ${clock("2026-12-03T10:16:00Z")}. What you see is the result from ${clock("2026-12-03T10:14:00Z")}. Run the checks again.`,
    );
    expect(within(alert).queryByRole("button")).toBeNull();
    expect(screen.queryByText(/updates after every change/)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Run checks" }));
    await waitFor(() =>
      expect(
        requests.filter((r) => r.path.endsWith("/score/recalculate")),
      ).toHaveLength(1),
    );
  });
});

describe("the approval line", () => {
  it("says why the Layer can't be approved", async () => {
    renderApp(
      backend(
        score([...CORE_SCORED.slice(0, 1), layerScore("core", 74.9, 10)]),
      ),
      core,
    );

    const line = await screen.findByLabelText("Approval");
    expect(line).toHaveTextContent(
      "Can't be approved3 errors to fix, under the minimum of 80",
    );
  });

  it("is ready to approve with no errors above the minimum", async () => {
    renderApp(backend(score(CORE_SCORED, [])), core);

    expect(await screen.findByLabelText("Approval")).toHaveTextContent(
      "Ready to approveNo errors, above the minimum of 80",
    );
  });

  it("is Approved when the Layer already is", async () => {
    renderApp(
      backend(score(CORE_SCORED, []), {
        approvals: [approval("core", "approved"), approval("mart", "draft")],
      }),
      core,
    );

    expect(await screen.findByLabelText("Approval")).toHaveTextContent(
      "Approved",
    );
    expect(screen.queryByText(/Can't be approved/)).toBeNull();
  });

  it("names Core when the Mart's Core isn't approved yet", async () => {
    const failed = [
      failure("pii_in_mart", "info", "mart.snap.national_id_hash", "PII.", {
        layer: "mart",
      }),
    ];
    renderApp(backend(score(CORE_SCORED, failed)), mart);

    expect(await screen.findByLabelText("Approval")).toHaveTextContent(
      "Can't be approvedCore isn't approved yet",
    );
  });

  it("lets the Mart be approved once Core is", async () => {
    renderApp(
      backend(score(CORE_SCORED, []), {
        approvals: [approval("core", "approved"), approval("mart", "draft")],
      }),
      mart,
    );

    expect(await screen.findByLabelText("Approval")).toHaveTextContent(
      "Ready to approve",
    );
  });
});

describe("the results", () => {
  it("counts the failing checks and lists them errors first", async () => {
    renderApp(backend(score(CORE_SCORED)), core);

    expect(
      await screen.findByText(
        "6 of 24 checks fail. Fix errors first: they hold the grade at C and block approval.",
      ),
    ).toBeInTheDocument();
    const list = screen.getByRole("region", { name: "Results" });
    const titles = within(list)
      .getAllByRole("group", { hidden: true })
      .map((g) => g.getAttribute("aria-label"));
    expect(titles.slice(0, 6)).toEqual([
      "Every fact has a grain statement",
      "Every fact has at least one dimension foreign key",
      "All mapped input columns exist",
      "Every measure declares additivity",
      "Every dimension declares an SCD type",
      "Every DW table has a description",
    ]);
  });

  it("says all checks pass when none fails", async () => {
    renderApp(backend(score(CORE_SCORED, [])), core);

    expect(await screen.findByText("All 24 checks pass.")).toBeInTheDocument();
  });

  it("shows the category, the severity count and the fix hint of a failing check", async () => {
    renderApp(backend(score(CORE_SCORED)), core);

    const row = await screen.findByRole("group", {
      name: "Every fact has a grain statement",
    });
    expect(row).toHaveTextContent("Completeness");
    expect(within(row).getByText("1 error")).toBeInTheDocument();
    expect(row).toHaveTextContent(
      "Write what one row of the fact means in its grain statement.",
    );
    expect(row).not.toHaveTextContent("This needs a design change");
    const info = screen.getByRole("group", {
      name: "Every DW table has a description",
    });
    expect(within(info).getByText("1 info")).toBeInTheDocument();
  });

  it("offers Explain on every failure, with the check as context for the Assistant", async () => {
    renderApp(backend(score(CORE_SCORED), { permissions: EDITOR }), core);

    await screen.findByText(/6 of 24 checks fail/);
    expect(screen.getAllByRole("button", { name: "Explain" })).toHaveLength(6);
  });

  it("gives each failure a fix button or Propose fix, never both", async () => {
    renderApp(backend(score(CORE_SCORED), { permissions: EDITOR }), core);

    const grain = await screen.findByRole("group", {
      name: "Every fact has a grain statement",
    });
    expect(
      within(grain).getByRole("button", { name: "Edit in Model" }),
    ).toBeInTheDocument();
    expect(
      within(grain).queryByRole("button", { name: "Propose fix" }),
    ).toBeNull();

    const design = screen.getByRole("group", {
      name: "Every fact has at least one dimension foreign key",
    });
    expect(design).toHaveTextContent(
      "This needs a design change: Propose fix asks the Assistant to draft it.",
    );
    expect(
      within(design).getByRole("button", { name: "Propose fix" }),
    ).toBeInTheDocument();
    expect(
      within(design).queryByRole("button", { name: /in Model/ }),
    ).toBeNull();
    // Explain comes first.
    const buttons = within(design).getAllByRole("button");
    expect(buttons.map((b) => b.textContent)).toEqual([
      "Explain",
      "Propose fix",
    ]);
  });

  it("opens Model with the table's Edit dialog or the column's, ready to fix", async () => {
    renderApp(backend(score(CORE_SCORED), { permissions: EDITOR }), core);

    const grain = await screen.findByRole("group", {
      name: "Every fact has a grain statement",
    });
    fireEvent.click(
      within(grain).getByRole("button", { name: "Edit in Model" }),
    );
    expect(params().get("folder")).toBe("dw/core/model");
    expect(params().get("table")).toBe(COMPLAINT);
    expect(params().get("rename")).toBe("1");
  });

  it("opens Model with a column's Edit dialog", async () => {
    renderApp(backend(score(CORE_SCORED), { permissions: EDITOR }), core);

    const additivity = await screen.findByRole("group", {
      name: "Every measure declares additivity",
    });
    fireEvent.click(
      within(additivity).getByRole("button", { name: "Edit in Model" }),
    );
    expect(params().get("folder")).toBe("dw/core/model");
    expect(params().get("table")).toBe(TXN);
    expect(params().get("column")).toBe(CHANNEL);
  });

  it("opens Mappings with the column selected", async () => {
    renderApp(backend(score(CORE_SCORED), { permissions: EDITOR }), core);

    const inputs = await screen.findByRole("group", {
      name: "All mapped input columns exist",
    });
    fireEvent.click(
      within(inputs).getByRole("button", { name: "Edit in Mappings" }),
    );
    expect(params().get("folder")).toBe("dw/core/mappings");
    expect(params().get("table")).toBe(TXN);
    expect(params().get("column")).toBe(CHANNEL);
  });

  it("links the object name to it on Model", async () => {
    renderApp(backend(score(CORE_SCORED)), core);

    const grain = await screen.findByRole("group", {
      name: "Every fact has a grain statement",
    });
    fireEvent.click(
      within(grain).getByRole("link", { name: "core.fact_complaint" }),
    );
    expect(params().get("folder")).toBe("dw/core/model");
    expect(params().get("table")).toBe(COMPLAINT);
    expect(params().get("column")).toBeNull();
  });

  it("offers Fix impacts for a check propagation fixes", async () => {
    const failed = [
      failure(
        "no_source_removed_inputs",
        "error",
        "core.fact_transaction.channel_key",
        "Reads a removed column.",
        {
          object_type: "column",
          object_id: CHANNEL,
          table_id: TXN,
          link: `?table=${TXN}&column=${CHANNEL}`,
        },
      ),
    ];
    renderApp(
      backend(score(CORE_SCORED, failed), { permissions: EDITOR }),
      core,
    );

    const row = await screen.findByRole("group", {
      name: "No mapping reads a column removed from the source",
    });
    expect(
      within(row).getByRole("button", { name: "Fix impacts" }),
    ).toBeInTheDocument();
    expect(
      within(row).queryByRole("button", { name: /Propose fix/ }),
    ).toBeNull();
  });

  it("lists the passing checks in one collapsed row, then the disabled ones", async () => {
    renderApp(
      backend(score(CORE_SCORED, FAILURES, { disabled_checks: [disabled()] })),
      core,
    );

    // 24 checks, one disabled: 23 apply; 6 fail, so 17 pass.
    expect(
      await screen.findByText(
        "6 of 23 checks fail. Fix errors first: they hold the grade at C and block approval.",
      ),
    ).toBeInTheDocument();
    const passes = screen.getByRole("group", { name: "17 checks pass" });
    expect(passes).not.toHaveAttribute("open");
    expect(passes).toHaveTextContent("1 disabled");
    expect(passes).toHaveTextContent("Every column is covered in every branch");
    expect(passes).toHaveTextContent("Disabled");
    expect(passes).toHaveTextContent(
      `Kept for the regulator's branch hierarchy. Eslam Zaki, 28 Nov 2026.`,
    );
    expect(screen.getByText(/is scored by 23 fixed rules/)).toBeInTheDocument();
  });
});

describe("permissions", () => {
  it("hides every button from a viewer, keeping the object link", async () => {
    renderApp(backend(score(CORE_SCORED)), core);

    const grain = await screen.findByRole("group", {
      name: "Every fact has a grain statement",
    });
    expect(within(grain).getByRole("link")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Explain" })).toBeNull();
    expect(screen.queryByRole("button", { name: /in Model/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Propose fix" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Run checks" })).toBeNull();
  });

  it("gives Explain to who may ask, but Propose fix only with change_set.review too", async () => {
    renderApp(
      backend(score(CORE_SCORED), {
        permissions: ["assistant.ask", "workspace.view"],
      }),
      core,
    );

    await screen.findByText(/6 of 24 checks fail/);
    expect(screen.getAllByRole("button", { name: "Explain" })).toHaveLength(6);
    expect(screen.queryByRole("button", { name: "Propose fix" })).toBeNull();
    expect(screen.queryByRole("button", { name: /in Model/ })).toBeNull();
  });

  it("gives the edit buttons to who may edit the schema", async () => {
    renderApp(
      backend(score(CORE_SCORED), {
        permissions: ["dw_schema.edit", "workspace.view"],
      }),
      core,
    );

    await screen.findByText(/6 of 24 checks fail/);
    expect(
      screen.getAllByRole("button", { name: /in (Model|Mappings)/ }).length,
    ).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: "Explain" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Propose fix" })).toBeNull();
  });

  it("offers no button in an archived Workspace", async () => {
    renderApp(
      backend(score(CORE_SCORED), { permissions: EDITOR, status: "archived" }),
      core,
    );

    await screen.findByText(/6 of 24 checks fail/);
    expect(screen.queryByRole("button", { name: "Explain" })).toBeNull();
    expect(screen.queryByRole("button", { name: /in Model/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Propose fix" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Run checks" })).toBeNull();
  });
});

describe("Run checks", () => {
  it("runs the checks, disabled and reading Running checks meanwhile", async () => {
    const current = score(CORE_SCORED);
    const fake = backend(current, { permissions: EDITOR });
    let finish: (() => void) | undefined;
    const requests = renderApp((r) => {
      if (r.method === "POST" && r.path.endsWith("/score/recalculate")) {
        return new Promise((resolve) => {
          finish = () => resolve(fake(r));
        });
      }
      return fake(r);
    }, core);

    fireEvent.click(await screen.findByRole("button", { name: "Run checks" }));

    expect(
      await screen.findByRole("button", { name: "Running checks…" }),
    ).toBeDisabled();
    finish?.();
    expect(
      await screen.findByRole("button", { name: "Run checks" }),
    ).toBeEnabled();
    expect(
      requests.filter(
        (r) => r.method === "POST" && r.path.endsWith("/score/recalculate"),
      ),
    ).toHaveLength(1);
  });

  it("shows the error under the header when it fails", async () => {
    const fake = backend(score(CORE_SCORED), { permissions: EDITOR });
    renderApp((r) => {
      if (r.method === "POST" && r.path.endsWith("/score/recalculate")) {
        return json(
          { error: { code: "boom", message: "The scorer is down." } },
          500,
        );
      }
      return fake(r);
    }, core);

    fireEvent.click(await screen.findByRole("button", { name: "Run checks" }));

    expect(await screen.findByText(/The scorer is down\./)).toBeInTheDocument();
  });
});

describe("edge cases", () => {
  it("gives a check the page does not know only Explain", async () => {
    const failed = [
      failure("brand_new_check", "warning", "core.dim_x", "Odd."),
    ];
    renderApp(
      backend(score(CORE_SCORED, failed), { permissions: EDITOR }),
      core,
    );

    const row = await screen.findByRole("group", { name: "brand_new_check" });
    expect(
      within(row)
        .getAllByRole("button")
        .map((b) => b.textContent),
    ).toEqual(["Explain"]);
  });

  it("lists an object that fails the same check twice", async () => {
    const twice = [FAILURES[2]!, { ...FAILURES[2]!, message: "Again." }];
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    renderApp(backend(score(CORE_SCORED, twice)), core);

    const row = await screen.findByRole("group", {
      name: "Every fact has a grain statement",
    });
    expect(within(row).getAllByRole("link")).toHaveLength(2);
    expect(
      errors.mock.calls.filter((c) => String(c[0]).includes("same key")),
    ).toEqual([]);
    errors.mockRestore();
  });

  it("keeps Run checks in the header when the score fails to load", async () => {
    const fake = backend(score(CORE_SCORED), { permissions: EDITOR });
    renderApp((r) => {
      if (r.method === "GET" && r.path === `${API}/data-warehouse/score`) {
        return json({ error: { code: "boom", message: "Down." } }, 500);
      }
      return fake(r);
    }, core);

    expect(
      await screen.findByText(/Could not load the score/),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Run checks" }),
    ).toBeInTheDocument();
  });

  it("shows the page without the columns count when the tables fail to load", async () => {
    const fake = backend(score(CORE_SCORED));
    renderApp((r) => {
      if (r.path === `${API}/data-warehouse/tables`) {
        return json({ error: { code: "boom", message: "Down." } }, 500);
      }
      return fake(r);
    }, core);

    const facts = await screen.findByText(/10 tables/);
    expect(facts).not.toHaveTextContent("columns");
  });
});

describe("a Layer with no tables", () => {
  it("is Not scored for Core, with Open Model and no Run checks", async () => {
    renderApp(
      backend(
        score(
          [
            layerScore("staging", 95, 2),
            layerScore("core", null, 0),
            layerScore("mart", null, 0),
          ],
          [],
        ),
        { permissions: EDITOR },
      ),
      core,
    );

    expect(await screen.findByText("Not scored")).toBeInTheDocument();
    expect(
      screen.getByText(
        "Core has no tables yet. Generate the Core Layer on Model; it is scored as soon as it has tables.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Run checks" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Open Model" }));
    expect(params().get("folder")).toBe("dw/core/model");
  });

  it("explains the Mart needs an accepted Core fact", async () => {
    renderApp(
      backend(
        score([layerScore("core", 85.1, 10), layerScore("mart", null, 0)], []),
      ),
      mart,
    );

    expect(
      await screen.findByText(
        "Mart has no tables yet. Generate the Mart Layer on Model once Core has an accepted fact; it is scored as soon as it has tables.",
      ),
    ).toBeInTheDocument();
  });
});

describe("the Mart Checks page", () => {
  it("uses its own checks and only its own failures", async () => {
    const failed = [
      failure("pii_in_mart", "info", "mart.snap.national_id_hash", "PII.", {
        layer: "mart",
      }),
      ...FAILURES,
    ];
    renderApp(backend(score(CORE_SCORED, failed)), mart);

    expect(
      await screen.findByRole("heading", { name: /Mart checks/ }),
    ).toBeInTheDocument();
    // pii_in_mart applies to Mart, fact_fk_is_lookup does not.
    expect(
      screen.getByText(
        "1 of 24 checks fail. Fix errors first: they hold the grade at C and block approval.",
      ),
    ).toBeInTheDocument();
    const row = screen.getByRole("group", {
      name: "PII-derived columns reaching the Mart are flagged",
    });
    fireEvent.click(
      within(row).getByRole("link", { name: "mart.snap.national_id_hash" }),
    );
    expect(params().get("folder")).toBe("dw/mart/model");
  });

  it("sends Review in Mappings to the Mart's Mappings", async () => {
    const failed = [
      failure("pii_in_mart", "info", "mart.snap.national_id_hash", "PII.", {
        layer: "mart",
        object_type: "column",
        object_id: CHANNEL,
        table_id: TXN,
        link: `?table=${TXN}&column=${CHANNEL}`,
      }),
    ];
    renderApp(
      backend(score(CORE_SCORED, failed), { permissions: EDITOR }),
      mart,
    );

    fireEvent.click(
      await screen.findByRole("button", { name: "Review in Mappings" }),
    );
    expect(params().get("folder")).toBe("dw/mart/mappings");
    expect(params().get("column")).toBe(CHANNEL);
  });
});

describe("the Data Warehouse KPI checks", () => {
  const KPI = "e0000000-0000-4000-8000-000000000001";
  const kpiFailures = [
    failure("kpi_has_description", "info", "Churn rate", "No description.", {
      layer: "dw",
      object_type: "kpi",
      object_id: KPI,
      table_id: KPI,
      link: `?kpi=${KPI}`,
    }),
    failure("kpi_links_measure", "warning", "Margin", "Links no measure.", {
      layer: "dw",
      object_type: "kpi",
      object_id: "e0000000-0000-4000-8000-000000000002",
      table_id: "e0000000-0000-4000-8000-000000000002",
      link: "?kpi=e0000000-0000-4000-8000-000000000002",
    }),
  ];
  const kpis = `/workspaces/${WORKSPACE_ID}?folder=dw/kpis`;

  it("shows a warning above the KPIs, one line per failure, with Explain", async () => {
    renderApp(
      backend(score(CORE_SCORED, [...FAILURES, ...kpiFailures]), {
        permissions: EDITOR,
      }),
      kpis,
    );

    const callout = await screen.findByRole("region", { name: "KPI checks" });
    expect(callout).toHaveTextContent("2 KPIs need attention");
    expect(callout).toHaveTextContent("Churn rate: No description.");
    expect(callout).toHaveTextContent("Margin: Links no measure.");
    expect(
      within(callout).getByRole("link", { name: "Churn rate" }),
    ).toHaveAttribute("href", `?folder=dw%2Fkpis&kpi=${KPI}`);
    expect(
      within(callout).getAllByRole("button", { name: "Explain" }),
    ).toHaveLength(2);
  });

  it("hides Explain from who cannot ask", async () => {
    renderApp(backend(score(CORE_SCORED, kpiFailures)), kpis);

    const callout = await screen.findByRole("region", { name: "KPI checks" });
    expect(within(callout).queryByRole("button")).toBeNull();
  });

  it("shows nothing when the checks pass", async () => {
    renderApp(backend(score(CORE_SCORED, FAILURES)), kpis);

    await screen.findByRole("heading", { name: "Data Warehouse KPIs" });
    expect(screen.queryByRole("region", { name: "KPI checks" })).toBeNull();
  });
});
