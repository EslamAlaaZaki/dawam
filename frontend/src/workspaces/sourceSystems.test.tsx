import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { Me } from "../api/queries";
import type { SourceSystem } from "../api/systems";
import type { Workspace, WorkspaceRole } from "../api/workspaces";
import { currentLocation } from "../test/navigation";
import {
  apiError,
  json,
  renderApp,
  setCsrfCookie,
  type ApiRequest,
} from "../test/renderApp";

const WORKSPACE_ID = "11111111-1111-4111-8111-111111111111";
const PATH = `/workspaces/${WORKSPACE_ID}`;
const SYSTEMS = `/api/v1/workspaces/${WORKSPACE_ID}/systems`;

const ADA: Me = {
  id: "8d6f1c1e-1f43-4c1b-9b8f-5a1f2b3c4d5e",
  email: "ada@example.com",
  display_name: "Ada Lovelace",
  system_role: "user",
  must_change_password: false,
};

const PERMISSIONS: Record<WorkspaceRole, Workspace["permissions"]> = {
  owner: [
    "connection.manage",
    "connection.view",
    "objects.delete",
    "source_system.change_code",
    "source_system.create",
    "source_system.edit",
    "workspace.view",
  ],
  editor: ["source_system.create", "source_system.edit", "workspace.view"],
  viewer: ["workspace.view"],
};

function workspace(role: WorkspaceRole): Workspace {
  return {
    id: WORKSPACE_ID,
    name: "Retail DW",
    description: "",
    domain: "",
    role,
    permissions: PERMISSIONS[role],
    status: "active",
    archived_at: null,
    version: 1,
    created_at: "2026-01-05T09:00:00Z",
    updated_at: "2026-01-05T09:00:00Z",
  };
}

const CBS: SourceSystem = {
  id: "33333333-3333-4333-8333-333333333333",
  workspace_id: WORKSPACE_ID,
  name: "Core Banking",
  code: "cbs",
  description: "Accounts and ledgers",
  business_owner: "Head of Retail",
  technical_owner: "DBA team",
  version: 1,
  code_locked: false,
  created_at: "2026-01-05T09:00:00Z",
  updated_at: "2026-01-05T09:00:00Z",
};

function backend(
  role: WorkspaceRole,
  systems: SourceSystem[],
  handle: (r: ApiRequest) => Response | undefined = () => undefined,
) {
  return (r: ApiRequest) => {
    switch (`${r.method} ${r.path}`) {
      case "GET /api/v1/me":
        return json(ADA);
      case `GET /api/v1/workspaces/${WORKSPACE_ID}`:
        return json(workspace(role));
      case `GET /api/v1/workspaces/${WORKSPACE_ID}/members`:
        return json({ items: [] });
      case `GET ${SYSTEMS}`:
        return json({ items: systems, next_cursor: null });
      default:
        return handle(r);
    }
  };
}

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

function names(): (string | null | undefined)[] {
  return screen
    .getAllByRole("treeitem")
    .map((node) => node.getAttribute("aria-labelledby"))
    .map((id) => document.getElementById(id!)?.textContent);
}

describe("Source Systems in the folder tree", () => {
  it("shows each Source System under Systems with its sub-folders", async () => {
    renderApp(backend("viewer", [CBS]), PATH);

    // The tree starts closed: open Systems, then the system.
    fireEvent.keyDown(await screen.findByRole("treeitem", { name: "Systems" }), {
      key: "ArrowRight",
    });
    fireEvent.keyDown(await screen.findByRole("treeitem", { name: "Core Banking" }), {
      key: "ArrowRight",
    });

    const all = names();
    const start = all.indexOf("Core Banking");
    expect(all.slice(start, start + 8)).toEqual([
      "Core Banking",
      "Connection",
      "Source schema",
      "ER diagram",
      "Profiling",
      "PII",
      "Documents",
      "KPIs",
    ]);
    expect(screen.getByRole("treeitem", { name: "Core Banking" })).toHaveAttribute(
      "aria-level",
      "3",
    );
  });

  it("opens a system's sub-folder with an empty state", async () => {
    renderApp(backend("viewer", [CBS]), `${PATH}?folder=systems/${CBS.id}/profiling`);

    expect(await screen.findByRole("heading", { name: "Profiling" })).toBeInTheDocument();
  });
});

/** Opens the Add Source System popup from the Systems folder. */
async function openAddSystem() {
  fireEvent.click(await screen.findByRole("button", { name: "Add Source System" }));
  return screen.findByRole("dialog", { name: "Add Source System" });
}

/** Opens the Edit popup from the system's details. */
async function openEditSystem() {
  fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
  return screen.findByRole("dialog", { name: "Edit Source System" });
}

describe("the Systems folder", () => {
  it("aggregates source summaries for a viewer, who cannot add a system", async () => {
    const crm = { ...CBS, id: "44444444-4444-4444-8444-444444444444", name: "CRM", code: "crm" };
    const payments = { ...CBS, id: "55555555-5555-4555-8555-555555555555", name: "Payments", code: "payments" };
    const requests = renderApp(backend("viewer", [CBS, crm, payments], (request) => {
      if (request.path === `${SYSTEMS}/${payments.id}/summary`) return json({ has_snapshot: false });
      if (request.path === `${SYSTEMS}/${crm.id}/summary`) {
        return json({
          has_snapshot: true, table_count: 10, documented_tables: 4, profiled_tables: 5,
          profiled_pct: 50, relationships_to_review: 2, relationships_found: 3, relationships_accepted: 1,
          pii_to_review: 3, pii_found: 5, pii_accepted: 2,
        });
      }
      if (request.path === `${SYSTEMS}/${CBS.id}/summary`) {
        return json({
          has_snapshot: true, table_count: 40, documented_tables: 10, profiled_tables: 30,
          profiled_pct: 75, relationships_to_review: 7, relationships_found: 10, relationships_accepted: 3,
          pii_to_review: 0, pii_found: 4, pii_accepted: 4,
        });
      }
    }), `${PATH}?folder=systems`);

    const row = await screen.findByRole("row", { name: /Core Banking/ });
    expect(row).toHaveTextContent("cbs");
    expect(row).toHaveTextContent("Head of Retail");
    expect(await within(row).findByText("75%")).toBeInTheDocument();
    expect(within(row).getAllByRole("cell").slice(-3).map((cell) => cell.textContent)).toEqual(["40", "75%", "7"]);
    expect(within(row).getByRole("link", { name: "Core Banking" })).toHaveAttribute("href", `?folder=systems%2F${CBS.id}`);
    expect(await screen.findByText("2 with a schema snapshot · 1 without")).toBeInTheDocument();
    expect(screen.getByText("14 of 50 documented")).toBeInTheDocument();
    expect(screen.getByText("35 of 50 tables")).toBeInTheDocument();
    const relationships = screen.getByRole("link", { name: "Relationships. Open Source schema" });
    expect(within(relationships).getByText("9")).toBeInTheDocument();
    expect(within(relationships).getByText("to review")).toBeInTheDocument();
    expect(relationships).toHaveTextContent("13 found · 4 reviewed");
    expect(relationships).toHaveAttribute("href", `?folder=systems%2F${CBS.id}%2Fsource-schema&tab=relationships-current`);
    const pii = screen.getByRole("link", { name: "PII. Open PII" });
    expect(within(pii).getByText("3")).toBeInTheDocument();
    expect(within(pii).getByText("to review")).toBeInTheDocument();
    expect(pii).toHaveTextContent("9 found · 6 reviewed");
    expect(pii).toHaveAttribute("href", `?folder=systems%2F${crm.id}%2Fpii`);
    expect(screen.getByText(/No schema snapshot yet/)).toBeInTheDocument();
    expect(requests.filter((request) => request.path.endsWith("/summary")).map((request) => request.method)).toEqual(["GET", "GET", "GET"]);
    expect(screen.queryByRole("button", { name: "Add Source System" })).not.toBeInTheDocument();
    expect(within(row).queryByRole("button", { name: "Actions for Core Banking" })).not.toBeInTheDocument();
    expect(screen.getByText("Only owners and editors can add Source Systems.")).toBeInTheDocument();
  });

  it("links review cards to the first snapshot when nothing is pending", async () => {
    const crm = { ...CBS, id: "44444444-4444-4444-8444-444444444444", name: "CRM", code: "crm" };
    renderApp(backend("viewer", [crm, CBS], (request) => {
      if (request.path === `${SYSTEMS}/${crm.id}/summary`) return json({ has_snapshot: false });
      if (request.path === `${SYSTEMS}/${CBS.id}/summary`) {
        return json({
          has_snapshot: true, table_count: 1, documented_tables: 1, profiled_tables: 1,
          profiled_pct: 100, relationships_to_review: 0, relationships_found: 2, relationships_accepted: 2,
          pii_to_review: 0, pii_found: 1, pii_accepted: 1,
        });
      }
    }), `${PATH}?folder=systems`);

    expect(await screen.findByText("1 with a schema snapshot · 1 without")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Relationships. Open Source schema" })).toHaveAttribute(
      "href", `?folder=systems%2F${CBS.id}%2Fsource-schema&tab=relationships-current`,
    );
    expect(screen.getByRole("link", { name: "PII. Open PII" })).toHaveAttribute("href", `?folder=systems%2F${CBS.id}%2Fpii`);
  });

  it.each([
    { state: "no snapshot", response: () => json({ has_snapshot: false }), ready: /No schema snapshot yet/, value: "0" },
    { state: "an incomplete summary", response: () => apiError(500, "internal_error", "Summary unavailable."), ready: /Could not load the source summaries/, value: "—" },
  ])("links review cards to Systems with $state", async ({ response, ready, value }) => {
    renderApp(backend("viewer", [CBS], (request) => {
      if (request.path === `${SYSTEMS}/${CBS.id}/summary`) return response();
    }), `${PATH}?folder=systems`);

    expect(await screen.findByText(ready)).toBeInTheDocument();
    for (const title of ["Relationships", "PII"]) {
      const card = screen.getByRole("link", { name: `${title}. Open Systems` });
      expect(card).toHaveAttribute("href", "?folder=systems");
      expect(within(card).getByText(value)).toBeInTheDocument();
    }
  });

  it("lets an editor add a Source System and opens its folder", async () => {
    const systems: SourceSystem[] = [];
    const requests = renderApp(
      backend("editor", systems, (r) => {
        if (r.method === "POST" && r.path === SYSTEMS) {
          systems.push(CBS);
          return json(CBS, 201);
        }
      }),
      `${PATH}?folder=systems`,
    );

    const form = await openAddSystem();
    fireEvent.change(within(form).getByLabelText("Name"), { target: { value: "Core Banking" } });
    fireEvent.change(within(form).getByLabelText("System Code"), { target: { value: "cbs" } });
    fireEvent.change(within(form).getByLabelText("Business owner"), {
      target: { value: "Head of Retail" },
    });
    fireEvent.click(within(form).getByRole("button", { name: "Add Source System" }));

    await waitFor(() =>
      expect(currentLocation()).toBe(`${PATH}?folder=systems%2F${CBS.id}`),
    );
    expect(requests.find((r) => r.method === "POST")?.body).toEqual({
      name: "Core Banking",
      code: "cbs",
      description: "",
      business_owner: "Head of Retail",
      technical_owner: "",
    });
    expect(await screen.findByRole("treeitem", { name: "Core Banking" })).toBeInTheDocument();
  });

  it("shows why a System Code is refused", async () => {
    renderApp(
      backend("editor", [], (r) =>
        r.method === "POST" && r.path === SYSTEMS
          ? apiError(409, "system_code_taken", "Another Source System has that System Code.")
          : undefined,
      ),
      `${PATH}?folder=systems`,
    );

    const form = await openAddSystem();
    fireEvent.change(within(form).getByLabelText("Name"), { target: { value: "Core" } });
    fireEvent.change(within(form).getByLabelText("System Code"), { target: { value: "cbs" } });
    fireEvent.click(within(form).getByRole("button", { name: "Add Source System" }));

    expect(await within(form).findByRole("alert")).toHaveTextContent(
      "Another Source System has that System Code.",
    );
  });
});

describe("a Source System's details", () => {
  const FOLDER = `${PATH}?folder=systems/${CBS.id}`;

  it("is read-only for a viewer", async () => {
    renderApp(backend("viewer", [CBS]), FOLDER);

    expect(await screen.findByRole("heading", { name: /Core Banking/ })).toBeInTheDocument();
    expect(screen.getByText("DBA team")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "More actions" })).not.toBeInTheDocument();
  });

  it("lets an editor edit it but not the System Code", async () => {
    const requests = renderApp(
      backend("editor", [CBS], (r) =>
        r.method === "PATCH" ? json({ ...CBS, technical_owner: "Platform", version: 2 }) : undefined,
      ),
      FOLDER,
    );

    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit Source System" });
    expect(within(dialog).getByLabelText("System Code")).toHaveAttribute("readonly");
    fireEvent.change(within(dialog).getByLabelText("Technical owner"), {
      target: { value: "Platform" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(requests.find((r) => r.method === "PATCH")).toMatchObject({
      path: `${SYSTEMS}/${CBS.id}`,
      body: { version: 1, technical_owner: "Platform", code: "cbs" },
    });
  });

  it("lets an owner change the System Code", async () => {
    const requests = renderApp(
      backend("owner", [CBS], (r) =>
        r.method === "PATCH" ? json({ ...CBS, code: "core", version: 2 }) : undefined,
      ),
      FOLDER,
    );

    const dialog = await openEditSystem();
    const code = within(dialog).getByLabelText("System Code");
    expect(code).not.toHaveAttribute("readonly");
    fireEvent.change(code, { target: { value: "core" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await screen.findByText("Saved.");
    expect(requests.find((r) => r.method === "PATCH")?.body).toMatchObject({ code: "core" });
  });

  it("locks the System Code once the system has Staging tables", async () => {
    const requests = renderApp(
      backend("owner", [{ ...CBS, code_locked: true }], (r) =>
        r.method === "PATCH" ? json({ ...CBS, code_locked: true, name: "Core", version: 2 }) : undefined,
      ),
      FOLDER,
    );

    const dialog = await openEditSystem();
    const code = within(dialog).getByLabelText("System Code");
    expect(code).toHaveAttribute("readonly");
    expect(code).toHaveValue("cbs");
    expect(dialog).toHaveTextContent(
      "Locked: Staging tables are named after it (stg_cbs_…). It can be changed only until Staging is generated, by an owner.",
    );
    fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: "Core" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await screen.findByText("Saved.");
    expect(requests.find((r) => r.method === "PATCH")?.body).toMatchObject({
      name: "Core",
      code: "cbs",
    });
  });

  it("edits a system from its row in the Systems folder", async () => {
    const requests = renderApp(
      backend("editor", [CBS], (r) =>
        r.method === "PATCH" ? json({ ...CBS, name: "Core Banking 2", version: 2 }) : undefined,
      ),
      `${PATH}?folder=systems`,
    );

    const row = await screen.findByRole("row", { name: "Core Banking" });
    fireEvent.keyDown(within(row).getByRole("button", { name: "Actions for Core Banking" }), { key: "Enter" });
    fireEvent.click(await screen.findByRole("menuitem", { name: "Edit" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit Source System" });
    fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: "Core Banking 2" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(requests.find((r) => r.method === "PATCH")?.body).toMatchObject({
      version: 1,
      name: "Core Banking 2",
    });
  });

  it("deletes a system from its row only after confirming", async () => {
    const requests = renderApp(backend("owner", [CBS]), `${PATH}?folder=systems`);

    const row = await screen.findByRole("row", { name: "Core Banking" });
    fireEvent.keyDown(within(row).getByRole("button", { name: "Actions for Core Banking" }), { key: "Enter" });
    fireEvent.click(await screen.findByRole("menuitem", { name: "Delete" }));
    const dialog = await screen.findByRole("dialog", { name: "Delete Core Banking?" });
    expect(requests.some((r) => r.method === "DELETE")).toBe(false);
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete Source System" }));

    await waitFor(() =>
      expect(requests.find((r) => r.method === "DELETE")?.path).toBe(`${SYSTEMS}/${CBS.id}`),
    );
  });

  it("tells the editor when someone else changed the system first", async () => {
    renderApp(
      backend("owner", [CBS], (r) =>
        r.method === "PATCH"
          ? apiError(409, "version_conflict", "Someone else changed this Source System.")
          : undefined,
      ),
      FOLDER,
    );

    const dialog = await openEditSystem();
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Someone else changed this Source System since you opened it.",
    );
  });
});
