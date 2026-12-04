import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { currentLocation } from "../test/navigation";
import {
  json,
  renderApp,
  setCsrfCookie,
  type ApiRequest,
} from "../test/renderApp";

const WORKSPACE_ID = "11111111-1111-4111-8111-111111111111";
const API = `/api/v1/workspaces/${WORKSPACE_ID}`;
const PATH = `/workspaces/${WORKSPACE_ID}?folder=dw/staging/checks`;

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

/** The page shows times in the viewer's zone: expect them the same way. */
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

const CUSTOMERS = "a0000000-0000-4000-8000-000000000001";
const ACCOUNTS = "a0000000-0000-4000-8000-000000000002";
const TIER = "b0000000-0000-4000-8000-000000000001";
const ACCOUNT_ID = "b0000000-0000-4000-8000-000000000003";

function column(id: string, name: string, extra: object = {}) {
  return {
    column_id: id,
    column_name: name,
    data_type: { type: "string", length: 40 },
    is_system: false,
    role: "attribute",
    status: "present",
    review_flags: [],
    mapping_type: "direct",
    source_column_name: name,
    source_data_type: "varchar(40)",
    source_type: { type: "string", length: 40 },
    is_pii: false,
    mapping_version: 1,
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
      table_id: CUSTOMERS,
      table_name: "stg_cbs_customers",
      status: "present",
      review_flags: [],
      system_id: null,
      system_name: null,
      system_code: null,
      source_db_schema: "dbo",
      source_table_name: "customers",
      version: 1,
      edited_fields: [],
      naming_violations: [],
      columns: [
        column(TIER, "CustomerTier", {
          edited_fields: ["name"],
          naming_violations: [
            { code: "case_style", message: "m", expected: "lower" },
          ],
        }),
        column("b0000000-0000-4000-8000-000000000002", "unit_cost", {
          review_flags: [{ code: "lossy_type", message: "money" }],
        }),
      ],
    },
    {
      table_id: ACCOUNTS,
      table_name: "Stg_Accounts",
      status: "present",
      review_flags: [{ code: "placeholder", message: "Not Latin." }],
      system_id: null,
      system_name: null,
      system_code: null,
      source_db_schema: "dbo",
      source_table_name: "accounts",
      version: 1,
      edited_fields: [],
      naming_violations: [{ code: "prefix", message: "m", expected: "stg_" }],
      columns: [
        column(ACCOUNT_ID, "id", {
          data_type: { type: "integer" },
          source_data_type: "timestamp",
          source_type: { type: "timestamp" },
        }),
      ],
    },
  ],
  totals: {
    tables: 2,
    columns: 3,
    direct: 3,
    hashed: 0,
    audit: 0,
    to_review: 2,
    pii: 0,
    identifier_limit: 63,
  },
};

function failure(
  code: string,
  severity: "error" | "warning",
  tableId: string,
  name: string,
  message: string,
) {
  return {
    check_code: code,
    title: code,
    category: "traceability",
    severity,
    layer: "staging",
    object_type: "table",
    object_id: tableId,
    table_id: tableId,
    object_name: name,
    message,
    fix_hint: "",
    link: "",
  };
}

const FAILURES = [
  failure(
    "naming_conventions",
    "warning",
    CUSTOMERS,
    "stg_cbs_customers",
    "stg_cbs_customers.CustomerTier: Not lower case.",
  ),
  failure(
    "review_flags_resolved",
    "warning",
    CUSTOMERS,
    "stg_cbs_customers",
    "stg_cbs_customers.unit_cost: money became numeric(19,4).",
  ),
  failure(
    "review_flags_resolved",
    "warning",
    ACCOUNTS,
    "Stg_Accounts",
    "Stg_Accounts: Not Latin.",
  ),
  failure(
    "no_source_removed_inputs",
    "warning",
    ACCOUNTS,
    "Stg_Accounts",
    "Removed from the source: Stg_Accounts.old.",
  ),
];

function score(extra: object = {}, failed: object[] = FAILURES) {
  return {
    score: 91.4,
    grade: "A",
    capped: false,
    calculated_at: "2026-11-30T09:42:00Z",
    layers: [
      {
        layer: "staging",
        score: 88.2,
        grade: "B",
        scored: true,
        table_count: 2,
      },
      {
        layer: "core",
        score: null,
        grade: null,
        scored: false,
        table_count: 0,
      },
    ],
    tables: [],
    failed_checks: failed,
    checks_passed: 4,
    checks_failed: failed.length,
    disabled_checks: [],
    last_failure_at: null,
    ...extra,
  };
}

function run(staging: number | null) {
  return {
    id: `d0000000-0000-4000-8000-${String(Math.round(staging ?? 0)).padStart(12, "0")}`,
    score: 90,
    grade: "A",
    layers: [
      {
        layer: "staging",
        score: staging,
        grade: "B",
        scored: staging !== null,
        table_count: 2,
      },
    ],
    created_at: "2026-11-29T09:00:00Z",
  };
}

const HISTORY = [100, 100, 85, 88.2].map(run);

function backend(
  current: object,
  role: "viewer" | "asker" | "editor" = "viewer",
  history: object[] = HISTORY,
) {
  return (r: ApiRequest) => {
    switch (`${r.method} ${r.path}`) {
      case "GET /api/v1/me":
        return json(ADA);
      case `GET ${API}`:
        return json(
          role === "viewer"
            ? WORKSPACE
            : {
                ...WORKSPACE,
                role: role === "asker" ? "viewer" : role,
                permissions:
                  role === "asker"
                    ? ["assistant.ask", "workspace.view"]
                    : [
                        "assistant.ask",
                        "dw_schema.edit",
                        "change_set.review",
                        "workspace.view",
                      ],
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
        return json(MAPPINGS);
      case `GET ${API}/data-warehouse/score`:
        return json(current);
      case `GET ${API}/data-warehouse/score/history`:
        return json({ items: history });
      case `POST ${API}/data-warehouse/score/recalculate`:
        // A good run clears the failure, as the server does.
        current = score();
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

describe("the Staging Checks page", () => {
  it("shows the header, the score band and the trend", async () => {
    renderApp(backend(score()), PATH);

    expect(
      await screen.findByRole("heading", { name: /Staging checks/ }),
    ).toHaveTextContent("Grade B");
    expect(
      screen.getByText(
        "Staging is scored on naming and traceability only. Its score is kept apart from the Data Warehouse score.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/2 tables · 3 columns · 4 checks ·/),
    ).toHaveTextContent(
      `Scored ${at("2026-11-30T09:42:00Z")}, updates after every change`,
    );
    const band = screen.getByRole("region", { name: "Checks score" });
    expect(band).toHaveTextContent("88");
    expect(band).toHaveTextContent("/ 100");
    // 88.2 against 85 in the run before: up 3.
    expect(band).toHaveTextContent(
      "Up 3 since the last run. Not part of the Data Warehouse score.",
    );
    expect(
      within(band).getByRole("img", {
        name: "Staging checks score over the last 4 runs, from 100 to 88",
      }),
    ).toBeInTheDocument();
    expect(within(band).getByText("4 runs ago")).toBeInTheDocument();
    expect(within(band).getByText("Latest run")).toBeInTheDocument();
  });

  it("says the grade is capped while an error is unresolved", async () => {
    const failed = [
      ...FAILURES,
      failure(
        "mapping_parses",
        "error",
        CUSTOMERS,
        "stg_cbs_customers",
        "Does not parse: x.",
      ),
    ];
    const current = score(
      {
        layers: [
          {
            layer: "staging",
            score: 92,
            grade: "C",
            scored: true,
            table_count: 2,
          },
        ],
      },
      failed,
    );
    renderApp(backend(current), PATH);

    const band = await screen.findByRole("region", { name: "Checks score" });
    expect(band).toHaveTextContent(
      "Capped at grade C while 1 error is unresolved. The score alone would be grade A.",
    );
  });

  it("lists the failing checks first, errors before warnings, then one passing row", async () => {
    const failed = [
      ...FAILURES,
      failure(
        "mapping_parses",
        "error",
        CUSTOMERS,
        "stg_cbs_customers",
        "Does not parse: x.",
      ),
    ];
    renderApp(backend(score({}, failed)), PATH);

    await screen.findByRole("heading", { name: /Staging checks/ });
    expect(
      screen.getByText("4 of 5 checks fail. Fix errors first."),
    ).toBeInTheDocument();
    const titles = within(screen.getByRole("region", { name: "Results" }))
      .getAllByRole("group")
      .map((g) => g.getAttribute("aria-label"));
    expect(titles).toEqual([
      "Generated SQL is valid",
      "Names follow the Staging rules",
      "Every column still exists in the source",
      "Generated names and types are reviewed",
      "1 check passes",
    ]);
  });

  it("shows a failing check open with its objects, and the passing ones collapsed", async () => {
    renderApp(backend(score()), PATH);

    const review = await screen.findByRole("group", {
      name: "Generated names and types are reviewed",
    });
    expect(review).toHaveAttribute("open");
    expect(review).toHaveTextContent("2 issues");
    expect(review).toHaveTextContent(
      "DAWAM had to guess these names or types. Check each on Staging Mappings: set your own, or tick Keep as generated. Either resolves it.",
    );
    expect(review).toHaveTextContent(
      "stg_cbs_customers.unit_cost: money became numeric(19,4).",
    );
    expect(
      screen.getByRole("group", {
        name: "Every column still exists in the source",
      }),
    ).toHaveTextContent("Warning");

    // Types and SQL pass: one collapsed row, listing them with their group once opened.
    const passing = screen.getByRole("group", { name: "2 checks pass" });
    expect(passing).not.toHaveAttribute("open");
    expect(passing).toHaveTextContent("Generated SQL is validSQL");
    expect(passing).toHaveTextContent("Types can hold the source valuesTypes");
  });

  it("lists a disabled check under the passing row", async () => {
    renderApp(
      backend(
        score(
          {
            disabled_checks: [
              {
                check_code: "types_hold_source",
                title: "Types can hold the source values",
                category: "Traceability",
                severity: "error",
                reason: "Wide types are fine here.",
                disabled_by: "Eslam Zaki",
                disabled_at: "2026-11-28T10:00:00Z",
              },
            ],
          },
          FAILURES,
        ),
      ),
      PATH,
    );

    expect(
      await screen.findByText("3 of 4 checks fail. Fix errors first."),
    ).toBeInTheDocument();
    const passing = screen.getByRole("group", { name: "1 check passes" });
    expect(passing).toHaveTextContent("1 disabled");
    expect(passing).toHaveTextContent("Disabled");
    expect(passing).toHaveTextContent(
      "Wide types are fine here. Eslam Zaki, 28 Nov 2026.",
    );
  });

  it("says all five checks pass when nothing fails", async () => {
    renderApp(backend(score({}, [])), PATH);

    expect(await screen.findByText("All 5 checks pass.")).toBeInTheDocument();
    expect(
      screen.getByRole("group", { name: "5 checks pass" }),
    ).not.toHaveAttribute("open");
  });

  it("opens Mappings with the column, the table's Rename, or just the page", async () => {
    renderApp(backend(score(), "editor"), PATH);

    const naming = await screen.findByRole("group", {
      name: "Names follow the Staging rules",
    });
    expect(within(naming).getByText("Edited by you")).toBeInTheDocument();
    fireEvent.click(
      within(naming).getByRole("button", { name: "Rename in Mappings" }),
    );
    expect(currentLocation()).toBe(
      `/workspaces/${WORKSPACE_ID}?folder=dw%2Fstaging%2Fmappings&table=${CUSTOMERS}&column=${TIER}`,
    );
  });

  it("opens the Edit dialog of the column whose type cannot hold the source", async () => {
    const failed = [
      failure(
        "types_hold_source",
        "error",
        ACCOUNTS,
        "Stg_Accounts",
        "Stg_Accounts.id: integer can't hold timestamp values from the source.",
      ),
    ];
    renderApp(backend(score({}, failed), "editor"), PATH);

    const check = await screen.findByRole("group", {
      name: "Types can hold the source values",
    });
    expect(check).toHaveTextContent(
      "Error if incompatible, warning if narrower",
    );
    fireEvent.click(
      within(check).getByRole("button", { name: "Edit in Mappings" }),
    );
    expect(currentLocation()).toBe(
      `/workspaces/${WORKSPACE_ID}?folder=dw%2Fstaging%2Fmappings&table=${ACCOUNTS}&column=${ACCOUNT_ID}`,
    );
  });

  it("opens the Rename dialog for a flag on a table's own name", async () => {
    renderApp(backend(score(), "editor"), PATH);

    const review = await screen.findByRole("group", {
      name: "Generated names and types are reviewed",
    });
    const buttons = within(review).getAllByRole("button", {
      name: "Review in Mappings",
    });
    fireEvent.click(buttons[1]!);
    expect(currentLocation()).toBe(
      `/workspaces/${WORKSPACE_ID}?folder=dw%2Fstaging%2Fmappings&table=${ACCOUNTS}&rename=1`,
    );
  });

  it("opens just the Mappings page to drop what is removed, and offers Fix impacts", async () => {
    renderApp(backend(score(), "editor"), PATH);

    const removed = await screen.findByRole("group", {
      name: "Every column still exists in the source",
    });
    expect(
      within(removed).getByRole("button", { name: "Fix impacts" }),
    ).toBeInTheDocument();
    fireEvent.click(
      within(removed).getByRole("button", { name: "Drop in Mappings" }),
    );
    expect(currentLocation()).toBe(
      `/workspaces/${WORKSPACE_ID}?folder=dw%2Fstaging%2Fmappings`,
    );
  });

  it("says generated SQL failures are not fixable here", async () => {
    const failed = [
      failure(
        "mapping_parses",
        "error",
        CUSTOMERS,
        "stg_cbs_customers",
        "Does not parse: x.",
      ),
    ];
    renderApp(backend(score({}, failed)), PATH);

    const sql = await screen.findByRole("group", {
      name: "Generated SQL is valid",
    });
    expect(sql).toHaveTextContent("DAWAM writes this SQL");
    expect(within(sql).getByText("Not fixable here")).toBeInTheDocument();
    expect(
      within(sql).queryByRole("button", { name: /in Mappings/ }),
    ).not.toBeInTheDocument();
    // A viewer cannot ask the Assistant.
    expect(screen.queryByRole("button", { name: "Explain" })).toBeNull();
  });

  it("offers Explain on every failed object, before its fix, and never Propose fix", async () => {
    const failed = [
      FAILURES[0]!,
      failure(
        "mapping_parses",
        "error",
        CUSTOMERS,
        "stg_cbs_customers",
        "Does not parse: x.",
      ),
    ];
    renderApp(backend(score({}, failed), "asker"), PATH);

    const explains = await screen.findAllByRole("button", { name: "Explain" });
    expect(explains).toHaveLength(2);
    // The fix (or "Not fixable here") follows Explain.
    expect(explains[1]!.nextElementSibling).toHaveTextContent(
      "Rename in Mappings",
    );
    expect(explains[0]!.nextElementSibling).toHaveTextContent(
      "Not fixable here",
    );
    expect(screen.queryByRole("button", { name: "Propose fix" })).toBeNull();
  });

  it("hides Explain from a viewer without the Assistant", async () => {
    renderApp(backend(score()), PATH);

    await screen.findByRole("heading", { name: /Staging checks/ });
    expect(screen.queryByRole("button", { name: "Explain" })).toBeNull();
  });

  it("shows a failed run, and Run checks scores again for an editor", async () => {
    const stale = score({
      last_failure_at: "2026-11-30T09:44:00Z",
    });
    const requests = renderApp(backend(stale, "editor"), PATH);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      `The last run failed at ${clock("2026-11-30T09:44:00Z")}. What you see is the result from ${clock("2026-11-30T09:42:00Z")}. Run the checks again.`,
    );
    expect(
      within(alert).queryByRole("button", { name: "Retry scoring" }),
    ).toBeNull();
    expect(
      screen.getByText(new RegExp(`Scored ${at("2026-11-30T09:42:00Z")}$`)),
    ).toBeInTheDocument();
    expect(screen.queryByText(/updates after every change/)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Run checks" }));

    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(
      requests.filter((r) => r.path.endsWith("/score/recalculate")),
    ).toHaveLength(1);
    expect(screen.getByText(/updates after every change/)).toBeInTheDocument();
  });

  it("disables Run checks and reads Running checks while it runs", async () => {
    const fake = backend(score(), "editor");
    let finish: (() => void) | undefined;
    renderApp((r) => {
      if (r.method === "POST" && r.path.endsWith("/score/recalculate")) {
        return new Promise((resolve) => {
          finish = () => resolve(fake(r));
        });
      }
      return fake(r);
    }, PATH);

    fireEvent.click(await screen.findByRole("button", { name: "Run checks" }));

    const running = await screen.findByRole("button", {
      name: "Running checks…",
    });
    expect(running).toBeDisabled();
    finish?.();
    expect(
      await screen.findByRole("button", { name: "Run checks" }),
    ).toBeEnabled();
  });

  it("shows the error under the header when Run checks fails", async () => {
    const fake = backend(score(), "editor");
    renderApp((r) => {
      if (r.method === "POST" && r.path.endsWith("/score/recalculate")) {
        return json(
          { error: { code: "boom", message: "The scorer is down." } },
          500,
        );
      }
      return fake(r);
    }, PATH);

    fireEvent.click(await screen.findByRole("button", { name: "Run checks" }));

    expect(await screen.findByText(/The scorer is down\./)).toBeInTheDocument();
  });

  it("does not offer Run checks to a viewer", async () => {
    renderApp(
      backend(score({ last_failure_at: "2026-11-30T09:44:00Z" })),
      PATH,
    );

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Run checks" })).toBeNull();
  });

  it("does not offer Run checks, Explain or Fix impacts in an archived Workspace", async () => {
    const fake = backend(score(), "editor");
    renderApp((r) => {
      if (r.method === "GET" && r.path === API) {
        return json({
          ...WORKSPACE,
          role: "editor",
          status: "archived",
          permissions: [
            "assistant.ask",
            "dw_schema.edit",
            "change_set.review",
            "workspace.view",
          ],
        });
      }
      return fake(r);
    }, PATH);

    await screen.findByRole("heading", { name: /Staging checks/ });
    expect(screen.queryByRole("button", { name: "Run checks" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Explain" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Fix impacts" })).toBeNull();
  });

  it("is Not scored before Staging exists, with a way to Mappings", async () => {
    const empty = score(
      {
        layers: [
          {
            layer: "staging",
            score: null,
            grade: null,
            scored: false,
            table_count: 0,
          },
        ],
      },
      [],
    );
    renderApp(backend(empty), PATH);

    expect(await screen.findByText("Not scored")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Open Mappings" }));
    expect(currentLocation()).toBe(
      `/workspaces/${WORKSPACE_ID}?folder=dw%2Fstaging%2Fmappings`,
    );
  });
});
