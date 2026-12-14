import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { AuditEntry } from "../api/audit";
import type { Me } from "../api/queries";
import type { Workspace, WorkspaceRole } from "../api/workspaces";
import {
  json,
  renderApp,
  setCsrfCookie,
  type ApiRequest,
} from "../test/renderApp";

const WORKSPACE_ID = "11111111-1111-4111-8111-111111111111";
const BASE = `/api/v1/workspaces/${WORKSPACE_ID}/audit`;
const FOLDER = `/workspaces/${WORKSPACE_ID}?folder=audit`;
const MONA = "22222222-2222-4222-8222-222222222222";
const LAILA = "33333333-3333-4333-8333-333333333333";

const ADA: Me = {
  id: "8d6f1c1e-1f43-4c1b-9b8f-5a1f2b3c4d5e",
  email: "ada@example.com",
  display_name: "Ada Lovelace",
  system_role: "user",
  must_change_password: false,
};

const PERMISSIONS: Record<WorkspaceRole, Workspace["permissions"]> = {
  owner: ["audit.view", "workspace.view"],
  editor: ["workspace.view"],
  viewer: ["workspace.view"],
};

function entry(overrides: Partial<AuditEntry>): AuditEntry {
  return {
    id: crypto.randomUUID(),
    action: "edit",
    actor_id: MONA,
    actor_name: "Mona Adel",
    actor_former: false,
    via: "user",
    entity_type: "dw_column",
    entity_id: "c1",
    object_name: "core.dim_customer.email",
    old: null,
    new: null,
    created_at: "2026-12-11T13:56:00Z",
    ...overrides,
  };
}

const ENTRIES: AuditEntry[] = [
  entry({
    action: "accept",
    via: "user",
    entity_type: "catalog_suggestion",
    object_name: "crm.customers",
  }),
  entry({
    action: "start",
    via: "ai",
    entity_type: "job",
    object_name: "Assistant task",
  }),
  entry({
    old: { data_type: "varchar(120)" },
    new: { data_type: "varchar(255)" },
  }),
  entry({
    via: "propagation",
    object_name: "mart.customer_summary.email",
    old: { data_type: "varchar(120)" },
    new: { data_type: "varchar(255)" },
  }),
  entry({
    action: "start",
    actor_id: null,
    actor_name: null,
    via: "system",
    entity_type: "job",
    object_name: "Index document: glossary.pdf",
  }),
  entry({
    action: "cancel",
    entity_type: "job",
    object_name: "Re-index documents",
    new: { cause: "workspace_archived" },
  }),
  entry({
    action: "delete",
    actor_id: LAILA,
    actor_name: "Laila Hassan",
    actor_former: true,
    entity_type: "relationship",
    object_name: "orders.customer_id → customers.id",
  }),
  entry({
    action: "edit",
    entity_type: "kpi",
    object_name: "Net revenue",
    old: { formula_text: "SUM(amount)" },
    new: { formula_text: "SUM(amount) - SUM(discount)" },
  }),
];

function backend(role: WorkspaceRole, entries: AuditEntry[] = ENTRIES) {
  return (r: ApiRequest) => {
    switch (`${r.method} ${r.path}`) {
      case "GET /api/v1/me":
        return json(ADA);
      case `GET /api/v1/workspaces/${WORKSPACE_ID}`:
        return json({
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
        });
      case `GET /api/v1/workspaces/${WORKSPACE_ID}/systems`:
        return json({ items: [], next_cursor: null });
      case `GET ${BASE}/actors`:
        return json([
          { actor_id: MONA, name: "Mona Adel", former: false },
          { actor_id: LAILA, name: "Laila Hassan", former: true },
          { actor_id: null, name: "System", former: false },
        ]);
      case `GET ${BASE}`:
        return r.query.cursor
          ? json({
              items: [entry({ object_name: "core.dim_branch.code" })],
              next_cursor: null,
            })
          : json({
              items: entries,
              next_cursor: entries.length ? "next" : null,
            });
    }
  };
}

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

describe("the Audit management link", () => {
  it("comes after Document index for an owner", async () => {
    renderApp(backend("owner"), `/workspaces/${WORKSPACE_ID}`);

    const management = await screen.findByRole("navigation", { name: "Workspace management" });
    const links = within(management).getAllByRole("link");
    expect(links.map((link) => link.textContent)).toEqual(["Settings", "Document index", "Audit"]);
    const audit = within(management).getByRole("link", { name: "Audit" });
    fireEvent.click(audit);
    expect(audit).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("banner")).toHaveTextContent(/Retail DW\s*\/\s*Audit/);
  });

  it.each(["editor", "viewer"] as const)(
    "is not there for a %s",
    async (role) => {
      renderApp(backend(role), `/workspaces/${WORKSPACE_ID}`);

      const management = await screen.findByRole("navigation", { name: "Workspace management" });
      expect(
        within(management).queryByRole("link", { name: "Audit" }),
      ).not.toBeInTheDocument();
    },
  );
});

describe("the Audit page", () => {
  it("lists who, when, how, the object and what changed", async () => {
    renderApp(backend("owner"), FOLDER);

    expect(
      await screen.findByText(
        "Every change to the design and every job started or cancelled: who, when, how, and what changed.",
      ),
    ).toBeInTheDocument();
    const assistant = await screen.findByRole("row", {
      name: "Started job: Assistant task",
    });
    expect(assistant).toHaveTextContent("via Assistant");
    expect(assistant).toHaveTextContent("AI");
    expect(within(assistant).getAllByRole("cell")[4]).toHaveTextContent("—");

    const [edited, downstream] = screen.getAllByRole("row", {
      name: /^Edited DW column/,
    });
    expect(edited).toHaveTextContent("By hand");
    expect(within(edited!).getByText("varchar(120)").tagName).toBe("S");
    expect(edited).toHaveTextContent("varchar(255)");
    expect(downstream).toHaveTextContent("Applied downstream");
    expect(downstream).toHaveTextContent("Propagation");

    const indexing = screen.getByRole("row", {
      name: "Started job: Index document: glossary.pdf",
    });
    expect(indexing).toHaveTextContent("System");
    expect(
      screen.getByRole("row", { name: "Cancelled job: Re-index documents" }),
    ).toHaveTextContent("Archived the Workspace");
    expect(
      screen.getByRole("row", { name: /^Deleted relationship/ }),
    ).toHaveTextContent("Former member");
    expect(
      screen.getByRole("row", { name: "Edited KPI: Net revenue" }),
    ).toHaveTextContent("formula text");
  });

  it("tags accepting or rejecting an AI suggestion as AI", async () => {
    renderApp(backend("owner"), FOLDER);

    const accepted = await screen.findByRole("row", {
      name: "Accepted AI suggestion: crm.customers",
    });
    expect(accepted).toHaveTextContent("AI");
    expect(accepted).not.toHaveTextContent("By hand");
  });

  it("filters by change type, person and dates, and clears them", async () => {
    const requests = renderApp(backend("owner"), FOLDER);
    await screen.findByRole("row", { name: "Edited KPI: Net revenue" });
    expect(
      screen.queryByRole("button", { name: "Clear filters" }),
    ).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Change type" }));
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    fireEvent.click(screen.getByRole("button", { name: "Who" }));
    await screen.findByRole("button", {
      name: "Laila Hassan (former member)",
    });
    fireEvent.click(screen.getByRole("button", { name: "System" }));
    fireEvent.click(screen.getByRole("button", { name: "Date" }));
    fireEvent.change(screen.getByLabelText("From"), {
      target: { value: "2026-12-01" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Apply range" }));

    await waitFor(() => {
      const last = requests.filter((r) => r.path === BASE).at(-1)!;
      expect(last.query.action).toBe("edit");
      expect(last.query.actor).toBe("system");
      expect(last.query.since).toBeDefined();
    });
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    await waitFor(() => {
      const last = requests.filter((r) => r.path === BASE).at(-1)!;
      expect(last.query).toEqual({});
    });
  });

  it("ends the To day just before the next midnight", async () => {
    const requests = renderApp(backend("owner"), FOLDER);
    await screen.findByRole("row", { name: "Edited KPI: Net revenue" });

    fireEvent.click(screen.getByRole("button", { name: "Date" }));
    fireEvent.change(screen.getByLabelText("To"), {
      target: { value: "2026-12-10" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Apply range" }));

    await waitFor(() => {
      const last = requests.filter((r) => r.path === BASE).at(-1)!;
      expect(last.query.until).toBe(
        new Date(new Date(2026, 11, 11).getTime() - 1).toISOString(),
      );
    });
  });

  it("loads more with the cursor", async () => {
    const requests = renderApp(backend("owner"), FOLDER);

    fireEvent.click(await screen.findByRole("button", { name: "Load more" }));

    await screen.findByRole("row", {
      name: "Edited DW column: core.dim_branch.code",
    });
    expect(requests.filter((r) => r.path === BASE).at(-1)!.query.cursor).toBe(
      "next",
    );
  });

  it("says when there is nothing of this kind yet", async () => {
    renderApp(backend("owner", []), FOLDER);

    expect(
      await screen.findByText("No changes of this kind yet"),
    ).toBeInTheDocument();
  });
});
