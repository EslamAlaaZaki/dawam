import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { Me } from "../api/queries";
import type { SourceSystem } from "../api/systems";
import type { Workspace, WorkspaceRole } from "../api/workspaces";
import {
  CSRF_TOKEN,
  json,
  noContent,
  renderApp,
  setCsrfCookie,
  type ApiRequest,
} from "../test/renderApp";

const WORKSPACE_ID = "11111111-1111-4111-8111-111111111111";
const PATH = `/workspaces/${WORKSPACE_ID}`;
const API = `/api/v1/workspaces/${WORKSPACE_ID}`;

const ADA: Me = {
  id: "8d6f1c1e-1f43-4c1b-9b8f-5a1f2b3c4d5e",
  email: "ada@example.com",
  display_name: "Ada Lovelace",
  system_role: "user",
  must_change_password: false,
};

const PERMISSIONS: Record<WorkspaceRole, Workspace["permissions"]> = {
  owner: ["objects.delete", "source_system.edit", "workspace.view"],
  editor: ["source_system.edit", "workspace.view"],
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

const CRM: SourceSystem = {
  id: "33333333-3333-4333-8333-333333333333",
  workspace_id: WORKSPACE_ID,
  name: "CRM",
  code: "crm",
  description: "",
  business_owner: "",
  technical_owner: "",
  version: 1,
  code_locked: false,
  created_at: "2026-01-05T09:00:00Z",
  updated_at: "2026-01-05T09:00:00Z",
};

function backend(role: WorkspaceRole, systems: SourceSystem[] = []) {
  return (r: ApiRequest) => {
    switch (`${r.method} ${r.path}`) {
      case "GET /api/v1/me":
        return json(ADA);
      case `GET ${API}`:
        return json(workspace(role));
      case `GET ${API}/systems`:
        return json({ items: systems, next_cursor: null });
      case `DELETE ${API}/systems/${CRM.id}`:
        return noContent();
    }
  };
}

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

describe("deleting a Source System", () => {
  const FOLDER = `${PATH}?folder=systems/${CRM.id}`;

  it("lets an owner soft-delete it", async () => {
    const requests = renderApp(backend("owner", [CRM]), FOLDER);

    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument();
    fireEvent.keyDown(await screen.findByRole("button", { name: "More actions" }), { key: "Enter" });
    fireEvent.click(await screen.findByRole("menuitem", { name: "Delete source system" }));
    expect(requests.some((r) => r.method === "DELETE")).toBe(false);
    const dialog = await screen.findByRole("dialog", { name: /^Delete .*\?$/ });
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete Source System" }));

    await waitFor(() =>
      expect(requests.find((r) => r.method === "DELETE")).toMatchObject({
        path: `${API}/systems/${CRM.id}`,
        csrf: CSRF_TOKEN,
      }),
    );
  });

  it("is not offered to an editor", async () => {
    renderApp(backend("editor", [CRM]), FOLDER);

    expect(await screen.findByRole("button", { name: "Edit" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument();
  });
});
