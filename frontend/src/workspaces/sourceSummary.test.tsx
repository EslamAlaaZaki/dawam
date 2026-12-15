import { fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { Me } from "../api/queries";
import type { SourceSummary } from "../api/sourceSummary";
import type { SourceSystem } from "../api/systems";
import type { Workspace } from "../api/workspaces";
import { currentLocation } from "../test/navigation";
import { apiError, json, renderApp, setCsrfCookie, type ApiRequest } from "../test/renderApp";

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
  permissions: ["workspace.view"],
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

const SUMMARY: SourceSummary = {
  system_id: CBS.id,
  has_snapshot: true,
  table_count: 40,
  documented_tables: 10,
  documented_pct: 25,
  profiled_tables: 30,
  profiled_pct: 75,
  relationships_found: 12,
  relationships_accepted: 5,
  relationships_to_review: 7,
  pii_found: 4,
  pii_accepted: 1,
  pii_to_review: 3,
};

function backend(summary: () => Response, workspace = VIEWER, hasConnection = false) {
  return (r: ApiRequest) => {
    switch (`${r.method} ${r.path}`) {
      case "GET /api/v1/me":
        return json(ADA);
      case `GET ${API}`:
        return json(workspace);
      case `GET ${API}/members`:
        return json({ items: [] });
      case `GET ${API}/systems`:
        return json({ items: [CBS], next_cursor: null });
      case `GET ${API}/systems/${CBS.id}/summary`:
        return summary();
      case `GET ${API}/systems/${CBS.id}/import`:
        return json({ has_connection: hasConnection, imported: false });
      case `GET ${API}/data-warehouse`:
        return json({ set_up: false });
      case `GET ${API}/kpis`:
        return json({
          items: [{ review_state: "live" }, { review_state: "accepted" }],
          rule_suggestions: [], rejected_rule_suggestions: [], next_cursor: null,
        });
      case `GET ${API}/systems/${CBS.id}/files`:
        return json({
          items: [{ id: "f1", index_status: "indexed" }, { id: "f2", index_status: "indexed" }],
          next_cursor: null,
        });
      default:
        return undefined;
    }
  };
}

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

const FOLDER = `/workspaces/${WORKSPACE_ID}?folder=systems/${CBS.id}`;

describe("the Source System dashboard", () => {
  it("shows the table count with its documented share, the documents, profiling, relationships and PII", async () => {
    const requests = renderApp(backend(() => json(SUMMARY), VIEWER, true), FOLDER);

    const connection = within(await screen.findByRole("region", { name: "Connection" }));
    expect(await connection.findByText("Connected")).toBeVisible();
    expect(connection.getByText("Live connection")).toBeVisible();
    expect(connection.queryByText(/^user /)).toBeNull();
    expect(connection.queryByRole("button")).toBeNull();
    expect(requests.some((request) => request.path.endsWith("/connection"))).toBe(false);

    const dashboard = await screen.findByRole("region", { name: "Source summary" });
    const tile = (name: string) => within(dashboard).findByRole("link", { name });

    expect(await tile("Tables. Open Source schema")).toHaveTextContent("40tables and views10 of 40 documented");
    expect(await within(await tile("Documents. Open Documents")).findByText("2")).toBeInTheDocument();
    expect(await tile("Profiled. Open Profiling")).toHaveTextContent("75%30 of 40 tables");
    expect(await within(await tile("KPIs. Open KPIs")).findByText("2")).toBeInTheDocument();
    expect(requests.find((request) => request.path === `${API}/kpis`)?.query).toMatchObject({
      source_system_id: CBS.id,
      review: "catalog",
    });

    const findings = within(dashboard).getByRole("table", { name: "Findings" });
    const counts = (name: RegExp) => within(within(findings).getByRole("row", { name }))
      .getAllByRole("cell").slice(1, 4).map((cell) => cell.textContent);
    expect(counts(/^Relationships/)).toEqual(["12", "5", "7"]);
    expect(counts(/^PII/)).toEqual(["4", "1", "3"]);

    const attention = within(dashboard).getByRole("region", { name: "Needs attention" });
    expect(within(attention).getByText("7 relationships found, not reviewed yet")).toBeInTheDocument();
    expect(within(attention).getByText("3 PII columns found, not reviewed yet")).toBeInTheDocument();
    expect(within(attention).getByText("10 tables not profiled yet")).toBeInTheDocument();
    expect(within(attention).getByText("30 tables without a description")).toBeInTheDocument();
  });

  it("opens each card's folder and links findings to their pages", async () => {
    renderApp(backend(() => json(SUMMARY)), FOLDER);
    const dashboard = await screen.findByRole("region", { name: "Source summary" });
    const cases = [
      ["Tables. Open Source schema", "source-schema"],
      ["Documents. Open Documents", "documents"],
      ["Profiled. Open Profiling", "profiling"],
      ["KPIs. Open KPIs", "kpis"],
    ];
    const prefix = `systems/${CBS.id}/`;
    for (const [name, child] of cases) {
      expect(await within(dashboard).findByRole("link", { name })).toHaveAttribute(
        "href", "?" + new URLSearchParams({ folder: prefix + child }),
      );
    }
    const findings = within(dashboard).getByRole("table", { name: "Findings" });
    expect(within(findings).getByRole("link", { name: "Source schema" })).toHaveAttribute(
      "href", "?" + new URLSearchParams({ folder: prefix + "source-schema", tab: "relationships-current" }),
    );
    expect(within(findings).getByRole("link", { name: "PII" })).toHaveAttribute(
      "href", "?" + new URLSearchParams({ folder: prefix + "pii" }),
    );

    fireEvent.click(within(dashboard).getByRole("link", { name: "Profiled. Open Profiling" }));
    expect(await screen.findByRole("heading", { name: "Profiling" })).toBeInTheDocument();
  });

  it("shows the Workspace Overview using the same Source System summary before warehouse setup", async () => {
    const requests = renderApp(backend(() => json(SUMMARY)), `/workspaces/${WORKSPACE_ID}`);

    expect(await screen.findByRole("heading", { name: "Overview" })).toBeInTheDocument();
    const systems = screen.getByRole("table", { name: "Source Systems" });
    expect(await within(systems).findByText("75%")).toBeInTheDocument();
    expect(within(systems).getByText("40")).toBeInTheDocument();
    expect(within(systems).getByText("10")).toBeInTheDocument();
    expect(await screen.findByText("Not set up")).toBeInTheDocument();
    expect(screen.getByText("No AI review yet")).toBeInTheDocument();
    expect(requests.some((request) => request.path.endsWith("/evaluations"))).toBe(false);
    expect(requests.some((request) => request.path.endsWith("/summary"))).toBe(true);
  });

  it("offers connection setup before the first Snapshot", async () => {
    renderApp(
      backend(() => json({ ...SUMMARY, has_snapshot: false, table_count: 0 }), {
        ...VIEWER,
        role: "editor",
        permissions: ["workspace.view", "source_system.extract"],
      }),
      FOLDER,
    );

    const dashboard = await screen.findByRole("region", { name: "Source summary" });

    expect(await within(dashboard).findByRole("heading", { name: "No snapshot yet" })).toBeVisible();
    const setup = within(dashboard).getByRole("button", { name: "Set up connection" });
    fireEvent.click(setup);
    const sheet = await screen.findByRole("dialog", { name: "Connection" });
    fireEvent.mouseDown(within(sheet).getByRole("tab", { name: "Import from template" }), { button: 0 });
    fireEvent.click(within(sheet).getAllByRole("button", { name: "Close" })[1]!);
    expect(screen.queryByRole("dialog", { name: "Connection" })).toBeNull();
    expect(currentLocation()).toBe(FOLDER);
  });

  it("reports a failure to load", async () => {
    renderApp(backend(() => apiError(500, "internal", "Boom")), FOLDER);

    expect(await screen.findByText(/Could not load the source summary/)).toBeInTheDocument();
  });
});
