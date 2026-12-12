import { fireEvent, screen, within } from "@testing-library/react";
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
const checks = `/workspaces/${WORKSPACE_ID}?folder=dw/kpis/checks`;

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
  "workspace.view",
];

const id = (n: number) =>
  `e0000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const SYSTEM = id(100);

function failure(
  code: string,
  severity: "error" | "warning" | "info",
  n: number,
  name: string,
  message: string,
) {
  return {
    check_code: code,
    title: code,
    category: "x",
    severity,
    layer: "dw",
    object_type: "kpi",
    object_id: id(n),
    table_id: id(n),
    object_name: name,
    message,
    fix_hint: "",
    link: `?kpi=${id(n)}`,
  };
}

const LAYERS = [
  { layer: "core", score: 90, grade: "A", scored: true, table_count: 2 },
  { layer: "kpis", score: 72.9, grade: "C", scored: true, table_count: 4 },
];

function score(failed: object[]) {
  return {
    score: 80,
    grade: "B",
    capped: false,
    calculated_at: "2026-12-03T10:14:00Z",
    layers: LAYERS,
    tables: [],
    failed_checks: failed,
    checks_passed: 3,
    checks_failed: failed.length,
    disabled_checks: [],
    last_failure_at: null,
  };
}

const COVERAGE = [
  { kpi_id: id(1), source_system_id: SYSTEM, state: "supported" },
  { kpi_id: id(2), source_system_id: null, state: "needs_mapping" },
  { kpi_id: id(3), source_system_id: null, state: "needs_data" },
  { kpi_id: id(4), source_system_id: SYSTEM, state: "not_linked" },
];

const FAILED = [
  failure(
    "kpi_links_measure",
    "warning",
    3,
    "Complaint rate",
    "x is not linked",
  ),
  failure(
    "kpi_links_measure",
    "warning",
    4,
    "Churn",
    "Churn is not linked to any measure.",
  ),
  failure(
    "kpi_computable",
    "info",
    2,
    "Margin",
    "Needs mapping: fact_loan.amount aren't mapped yet",
  ),
];

function backend(failed: object[], permissions = ["workspace.view"]) {
  return (r: ApiRequest) => {
    switch (`${r.method} ${r.path}`) {
      case "GET /api/v1/me":
        return json(ADA);
      case `GET ${API}`:
        return json({
          id: WORKSPACE_ID,
          name: "Retail DW",
          description: "",
          domain: "",
          role: "editor",
          permissions,
          status: "active",
          archived_at: null,
          version: 1,
          created_at: "2026-01-05T09:00:00Z",
          updated_at: "2026-01-05T09:00:00Z",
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
        return json({
          items: [{ id: SYSTEM, name: "Core Banking", code: "cbs" }],
          next_cursor: null,
        });
      case `GET ${API}/data-warehouse/score`:
        return json(score(failed));
      case `GET ${API}/kpis/coverage`:
        return json({ items: failed.length ? COVERAGE : [COVERAGE[0]] });
      case `GET ${API}/kpis`:
        return json({
          items: [],
          next_cursor: null,
          rule_suggestions: [],
          rejected_rule_suggestions: [],
        });
      case `GET ${API}/kpis/linkable-columns`:
        return json({
          items: [
            {
              dw_column_id: id(50),
              table_id: id(60),
              layer: "mart",
              table_name: "fact_loan",
              column_name: "amount",
              role: "measure",
            },
          ],
        });
    }
    return undefined;
  };
}

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

const params = () => new URL(currentLocation(), "http://x").searchParams;

describe("the KPI Checks page", () => {
  it("shows the score, the coverage, the by-Source-System table and the failing checks", async () => {
    renderApp(backend(FAILED, EDITOR), checks);

    const heading = await screen.findByRole("heading", { name: /KPI checks/ });
    expect(heading).toHaveTextContent("Grade C");
    expect(screen.queryByText(/fixed rules, not by AI/)).toBeNull();
    expect(
      screen.getByText(/Scored .*, updates after every change/),
    ).toBeInTheDocument();
    const score = screen.getByRole("region", { name: "Checks score" });
    expect(score).toHaveTextContent("72");
    const coverage = screen.getByRole("region", { name: "Coverage" });
    expect(coverage).toHaveTextContent("1of 4 KPIs supported by the model");
    expect(within(coverage).getByRole("img")).toHaveAccessibleName(
      "1 supported, 1 needs mapping, 1 needs data, 0 needs redesign, 0 not in sources, 1 not linked",
    );
    const table = screen.getByRole("table", {
      name: "Coverage by Source System",
    });
    const cells = (row: HTMLElement) =>
      within(row)
        .getAllByRole("cell")
        .map((c) => c.textContent);
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows.map(cells)).toEqual([
      ["Core Banking", "1", "0", "0", "0", "0", "1", "2"],
      ["Data Warehouse", "0", "1", "1", "0", "0", "0", "2"],
    ]);
    expect(screen.getByText("2 of 5 checks fail.")).toBeInTheDocument();
    const links = screen.getByRole("group", {
      name: "Every KPI links to at least one measure",
    });
    expect(
      within(links).getByRole("link", { name: "Churn" }),
    ).toBeInTheDocument();
    expect(
      within(links).getAllByText("Not linked to any measure."),
    ).toHaveLength(2);
    expect(
      within(links).getAllByRole("button", { name: "Edit links" }),
    ).toHaveLength(2);
    expect(screen.getByText("3 checks pass")).toBeInTheDocument();
  });

  it("opens a KPI in Edit links and the Mappings of the layer holding the column", async () => {
    renderApp(backend(FAILED, EDITOR), checks);

    const links = await screen.findByRole("group", {
      name: "Every KPI links to at least one measure",
    });
    fireEvent.click(
      within(links).getAllByRole("button", { name: "Edit links" })[0]!,
    );
    expect(params().get("folder")).toBe("dw/kpis");
    expect(params().get("links")).toBe("1");
  });

  it("opens Mappings on the layer of the unmapped column", async () => {
    renderApp(backend(FAILED, EDITOR), checks);

    fireEvent.click(
      await screen.findByRole("button", { name: "Open Mappings" }),
    );
    expect(params().get("folder")).toBe("dw/mart/mappings");
    expect(params().get("table")).toBe(id(60));
  });

  it("lists a Formula SQL type mismatch with Explain and Edit KPI", async () => {
    const typed = failure(
      "kpi_sql_types",
      "error",
      5,
      "Fee income (SAR)",
      "The Formula SQL compares `dim_transaction_type.is_fee` (`boolean`, `NUMBER(1)` on Oracle) with the text `'Y'` in `WHERE t.is_fee = 'Y'`.",
    );
    renderApp(backend([typed], EDITOR), checks);

    const row = await screen.findByRole("group", {
      name: "Every KPI's Formula SQL compares columns with values of their type",
    });
    expect(within(row).getByText("Consistency")).toBeInTheDocument();
    expect(within(row).getByText("1 error")).toBeInTheDocument();
    expect(row).toHaveTextContent(
      "The Formula SQL compares dim_transaction_type.is_fee (boolean, NUMBER(1) on Oracle) with the text 'Y' in WHERE t.is_fee = 'Y'.",
    );
    expect(
      within(row).getByText("dim_transaction_type.is_fee").tagName,
    ).toBe("CODE");
    expect(
      within(row).getByRole("button", { name: "Explain" }),
    ).toBeInTheDocument();
    fireEvent.click(within(row).getByRole("button", { name: "Edit KPI" }));
    expect(params().get("folder")).toBe("dw/kpis");
    expect(params().get("kpi")).toBe(id(5));
    expect(params().get("links")).toBeNull();
  });

  it("says all checks pass when nothing fails", async () => {
    renderApp(backend([]), checks);

    expect(await screen.findByText("All 5 checks pass.")).toBeInTheDocument();
  });
});
