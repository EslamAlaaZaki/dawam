import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { LlmModel, LlmProvider } from "../api/llm";
import type { LlmBudgets, LlmUsage } from "../api/llmSettings";
import type { Me } from "../api/queries";
import {
  json,
  noContent,
  renderApp,
  setCsrfCookie,
  type ApiRequest,
} from "../test/renderApp";
import { selectOption } from "../test/selectOption";

const ROOT: Me = {
  id: "0b6c1f0e-1f43-4c1b-9b8f-5a1f2b3c4d5e",
  email: "root@example.com",
  display_name: "Root Admin",
  system_role: "admin",
  must_change_password: false,
};

const WORKSPACE = "7a1c0000-0000-4000-8000-000000000001";

function model(
  id: string,
  name: string,
  over: Partial<LlmModel> = {},
): LlmModel {
  return {
    id,
    provider_id: "5d3a8b1e-0000-4000-8000-000000000001",
    name,
    roles: ["agent"],
    context_window: null,
    tool_calling: true,
    streaming: true,
    json_schema: true,
    embedding_dimension: null,
    dimension_warning: null,
    limited: false,
    test_ok: true,
    test_error_code: null,
    test_error: null,
    last_tested_at: null,
    warnings: [],
    reasoning: {
      enabled: false,
      effort: null,
      budget_tokens: null,
      show: false,
    },
    created_at: "2026-01-05T09:00:00Z",
    updated_at: "2026-01-05T09:00:00Z",
    ...over,
  };
}

const HINT = "Dedicated embedding models usually give better document search";

const BIG = model("5d3a8b1e-0000-4000-8000-0000000000a1", "big");
const UNTESTED = model("5d3a8b1e-0000-4000-8000-0000000000a2", "fresh", {
  test_ok: null,
});
const EMBED = model("5d3a8b1e-0000-4000-8000-0000000000a3", "embed", {
  roles: ["embedding"],
});

const OTHER = model("5d3a8b1e-0000-4000-8000-0000000000a4", "other");
const CLOUD = model("5d3a8b1e-0000-4000-8000-0000000000b1", "cloud");

const EXTERNAL: LlmProvider = {
  id: "5d3a8b1e-0000-4000-8000-000000000009",
  name: "Cloud",
  adapter: "openai_compatible",
  base_url: "https://api.example.com/v1",
  has_api_key: true,
  internal: false,
  timeout_seconds: 60,
  models: [CLOUD],
  created_at: "2026-01-05T09:00:00Z",
  updated_at: "2026-01-05T09:00:00Z",
};

const PROVIDER: LlmProvider = {
  id: "5d3a8b1e-0000-4000-8000-000000000001",
  name: "Local",
  adapter: "openai_compatible",
  base_url: "http://vllm:8000/v1",
  has_api_key: false,
  internal: true,
  timeout_seconds: 60,
  models: [BIG, UNTESTED, EMBED, OTHER],
  created_at: "2026-01-05T09:00:00Z",
  updated_at: "2026-01-05T09:00:00Z",
};

const BUDGETS: LlmBudgets = {
  installation_monthly_token_budget: 1000,
  workspaces: [
    {
      workspace_id: WORKSPACE,
      workspace_name: "Core",
      monthly_token_budget: 500,
    },
  ],
  installation_monthly_cost_budget: null,
  workspace_cost_budgets: [
    {
      workspace_id: WORKSPACE,
      workspace_name: "Core",
      budget: { currency: "USD", amount: "20.000000" },
    },
  ],
};

const TOTALS = {
  prompt_tokens: 3_000_000,
  completion_tokens: 400_000,
  total_tokens: 3_400_000,
  calls: 2,
  estimated_calls: 0,
  cost: { amounts: [], unpriced_calls: 2 },
};

const USAGE: LlmUsage = {
  month: "2026-01",
  totals: TOTALS,
  installation_monthly_token_budget: 5_000_000,
  workspaces: [
    {
      workspace_id: WORKSPACE,
      workspace_name: "Core",
      totals: TOTALS,
      tokens_by_role: { agent: TOTALS.total_tokens },
      monthly_token_budget: 500,
    },
  ],
  users: [
    {
      user_id: ROOT.id,
      email: ROOT.email,
      display_name: "Root Admin",
      totals: TOTALS,
      tokens_by_role: { agent: TOTALS.total_tokens },
    },
  ],
};

const PRICE = {
  model_name: "big",
  currency: "USD",
  input_per_million: "3.000000",
  output_per_million: "15.000000",
  cached_input_per_million: "0.300000",
};

function api(extra?: (r: ApiRequest) => Response | undefined) {
  return (r: ApiRequest) => {
    if (r.path === "/api/v1/me") return json(ROOT);
    if (r.path === "/api/v1/admin/llm/providers")
      return json({ items: [PROVIDER, EXTERNAL] });
    if (r.path === "/api/v1/admin/llm/budgets") return json(BUDGETS);
    if (r.path === "/api/v1/admin/llm/usage") return json(USAGE);
    if (r.path === "/api/v1/admin/llm/prices" && r.method === "GET")
      return json({ prices: [PRICE] });
    if (r.path === "/api/v1/admin/workspaces") {
      return json({
        items: [{ id: WORKSPACE, name: "Core" }],
        next_cursor: null,
      });
    }
    return extra?.(r);
  };
}

/** The page's API with the Local provider holding just `models`. */
function withModels(
  models: LlmModel[],
  extra?: (r: ApiRequest) => Response | undefined,
) {
  return (r: ApiRequest) =>
    r.path === "/api/v1/admin/llm/providers"
      ? json({ items: [{ ...PROVIDER, models }] })
      : api(extra)(r);
}

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

describe("AI roles, budgets and usage page", () => {
  it("has no installation default model per role", async () => {
    renderApp(api(), "/admin/llm/settings");

    await screen.findByRole("row", { name: "Roles of big" });
    expect(screen.queryByLabelText(/^Agent model/)).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Embedding model")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /^Save roles of / }),
    ).not.toBeInTheDocument();
  });

  it("says the injection check is degraded while no model has the light role", async () => {
    renderApp(api(), "/admin/llm/settings");

    expect(
      await screen.findByText(
        /Injection check degraded: no light model assigned/,
      ),
    ).toBeInTheDocument();
  });

  it("drops the degraded note once a model has the light role", async () => {
    renderApp(
      withModels([model(BIG.id, "big", { roles: ["agent", "light"] })]),
      "/admin/llm/settings",
    );

    await screen.findByRole("row", { name: "Roles of big" });
    expect(
      screen.queryByText(/Injection check degraded/),
    ).not.toBeInTheDocument();
  });

  it("lists every model with provider, internal flag, last test and role checkboxes", async () => {
    renderApp(api(), "/admin/llm/settings");

    const big = await screen.findByRole("row", { name: "Roles of big" });
    expect(big).toHaveTextContent("Local");
    expect(big).toHaveTextContent("Internal");
    expect(big).toHaveTextContent("Passed");
    expect(within(big).getByLabelText("Agent role of big")).toBeChecked();
    expect(within(big).getByLabelText("Light role of big")).not.toBeChecked();
    expect(
      screen.getByRole("row", { name: "Roles of fresh" }),
    ).toHaveTextContent("Not tested");
  });

  it("saves any combination of roles for a model, and hints about embedding", async () => {
    const saved: LlmModel = { ...BIG, roles: ["agent", "light", "embedding"] };
    const requests = renderApp(
      api((r) =>
        r.method === "PUT" &&
        r.path === `/api/v1/admin/llm/models/${BIG.id}/roles`
          ? json(saved)
          : undefined,
      ),
      "/admin/llm/settings",
    );

    const row = await screen.findByRole("row", { name: "Roles of big" });
    expect(screen.queryByText(HINT)).not.toBeInTheDocument();
    fireEvent.click(within(row).getByLabelText("Light role of big"));
    fireEvent.click(within(row).getByLabelText("Embedding role of big"));
    expect(screen.getByText(HINT)).toBeInTheDocument();
    fireEvent.click(
      within(row).getByRole("button", { name: "Save roles of big" }),
    );

    await waitFor(() =>
      expect(
        requests.some(
          (r) =>
            r.path.endsWith("/roles") &&
            r.method === "PUT" &&
            r.path.includes("models"),
        ),
      ).toBe(true),
    );
    expect(requests.find((r) => r.path.includes("/models/"))?.body).toEqual({
      roles: ["agent", "light", "embedding"],
    });
  });

  it("gives a model the vision role, which reads scanned pages", async () => {
    const saved: LlmModel = { ...BIG, roles: ["agent", "vision"] };
    const requests = renderApp(
      api((r) =>
        r.method === "PUT" &&
        r.path === `/api/v1/admin/llm/models/${BIG.id}/roles`
          ? json(saved)
          : undefined,
      ),
      "/admin/llm/settings",
    );

    const row = await screen.findByRole("row", { name: "Roles of big" });
    expect(within(row).getByLabelText("Vision role of big")).not.toBeChecked();
    fireEvent.click(within(row).getByLabelText("Vision role of big"));
    fireEvent.click(
      within(row).getByRole("button", { name: "Save roles of big" }),
    );

    await waitFor(() =>
      expect(requests.find((r) => r.method === "PUT")?.body).toEqual({
        roles: ["agent", "vision"],
      }),
    );
  });

  it("shows the refusal when a role cannot be saved", async () => {
    renderApp(
      api((r) =>
        r.method === "PUT" && r.path.includes("/models/")
          ? json(
              {
                error: {
                  code: "embedding_test_failed",
                  message: "The embedding test failed: no embeddings here.",
                },
              },
              422,
            )
          : undefined,
      ),
      "/admin/llm/settings",
    );

    const row = await screen.findByRole("row", { name: "Roles of big" });
    fireEvent.click(within(row).getByLabelText("Embedding role of big"));
    fireEvent.click(
      within(row).getByRole("button", { name: "Save roles of big" }),
    );

    expect(
      await within(row).findByText(/no embeddings here/),
    ).toBeInTheDocument();
  });

  it("shows why a model is rejected for the agent role", async () => {
    const small = model("5d3a8b1e-0000-4000-8000-0000000000c1", "tiny", {
      roles: ["light"],
      context_window: 8192,
    });
    renderApp(
      withModels([small], (r) =>
        r.method === "PUT" && r.path.includes("/models/")
          ? json(
              {
                error: {
                  code: "context_window_too_small",
                  message:
                    "This model's context window is 8,192 tokens. The agent role needs at least 32K.",
                },
              },
              422,
            )
          : undefined,
      ),
      "/admin/llm/settings",
    );

    const row = await screen.findByRole("row", { name: "Roles of tiny" });
    fireEvent.click(within(row).getByLabelText("Agent role of tiny"));
    fireEvent.click(
      within(row).getByRole("button", { name: "Save roles of tiny" }),
    );

    expect(await within(row).findByRole("alert")).toHaveTextContent(
      "needs at least 32K",
    );
  });

  it("shows a model's warning next to its roles", async () => {
    const unknown = model("5d3a8b1e-0000-4000-8000-0000000000c2", "mystery", {
      warnings: ["The context window is unknown."],
    });
    renderApp(withModels([unknown]), "/admin/llm/settings");

    const row = await screen.findByRole("row", { name: "Roles of mystery" });

    expect(within(row).getByRole("note")).toHaveTextContent(
      "The context window is unknown.",
    );
  });

  describe("unticking a role a Workspace depends on", () => {
    const ROLES = `/api/v1/admin/llm/models/${BIG.id}/roles`;
    const conflict = (internalOnly: boolean) =>
      json(
        {
          error: {
            code: "replacement_required",
            message: "Choose a replacement.",
            details: {
              workspaces: [
                {
                  id: WORKSPACE,
                  name: "Core",
                  roles: ["agent"],
                  internal_only: internalOnly,
                },
              ],
            },
          },
        },
        409,
      );
    const untick = async (internalOnly: boolean) => {
      let first = true;
      const requests = renderApp(
        api((r) => {
          if (r.method !== "PUT" || r.path !== ROLES) return undefined;
          if (!first) return json({ ...BIG, roles: [] });
          first = false;
          return conflict(internalOnly);
        }),
        "/admin/llm/settings",
      );
      const row = await screen.findByRole("row", { name: "Roles of big" });
      fireEvent.click(within(row).getByLabelText("Agent role of big"));
      fireEvent.click(
        within(row).getByRole("button", { name: "Save roles of big" }),
      );
      return {
        requests,
        dialog: await screen.findByRole("dialog", { name: "Replace big?" }),
      };
    };
    const optionNames = (select: HTMLElement) => {
      expect(select).toHaveTextContent("Choose a model");
      fireEvent.click(select);
      return screen.getAllByRole("option").map((o) => o.textContent);
    };

    it("asks for a replacement per Workspace and role, then saves with it", async () => {
      const { requests, dialog } = await untick(false);
      const pick = within(dialog).getByLabelText("Core: Agent model");
      const confirm = within(dialog).getByRole("button", {
        name: "Replace and save roles",
      });

      expect(confirm).toBeDisabled();
      expect(optionNames(pick)).toEqual([
        "None: turn AI off in these Workspaces",
        "other",
        "cloud",
      ]);
      selectOption(pick, "other");
      fireEvent.click(confirm);

      await waitFor(() =>
        expect(requests.filter((r) => r.path === ROLES)).toHaveLength(2),
      );
      expect(requests.filter((r) => r.path === ROLES)[1]?.body).toEqual({
        roles: [],
        workspace_replacements: [
          { workspace_id: WORKSPACE, agent_model_id: OTHER.id },
        ],
      });
      await waitFor(() =>
        expect(
          screen.queryByRole("dialog", { name: "Replace big?" }),
        ).not.toBeInTheDocument(),
      );
    });

    it("offers an internal-only Workspace only internal models", async () => {
      const { dialog } = await untick(true);

      expect(
        optionNames(within(dialog).getByLabelText("Core: Agent model")),
      ).toEqual(["None: turn AI off in these Workspaces", "other"]);
      expect(dialog).toHaveTextContent("internal models only");
    });
  });

  it("sets the installation budget and a Workspace budget", async () => {
    const requests = renderApp(
      api((r) => (r.method === "PUT" ? noContent() : undefined)),
      "/admin/llm/settings",
    );

    fireEvent.mouseDown(await screen.findByRole("tab", { name: "Budgets" }), { button: 0 });
    const panel = await screen.findByRole("tabpanel", { name: "Budgets" });
    fireEvent.click(await within(panel).findByRole("button", { name: "Edit limits" }));
    const installation = within(await screen.findByRole("dialog", { name: "Edit limits" }));
    fireEvent.change(installation.getByLabelText("Tokens per month"), { target: { value: "2000" } });
    fireEvent.click(installation.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(requests.some((r) => r.method === "PUT")).toBe(true),
    );
    expect(requests.find((r) => r.method === "PUT")?.body).toEqual({
      monthly_token_budget: 2000,
    });

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    fireEvent.click(within(panel).getByRole("button", { name: "Add Workspace limit" }));
    const tokenForm = within(await screen.findByRole("dialog", { name: "Add Workspace limit" }));
    const workspacePicker = tokenForm.getByLabelText("Workspace");
    const form = workspacePicker.closest("form");
    expect(form?.checkValidity()).toBe(false);
    selectOption(workspacePicker, "Core");
    expect(form?.checkValidity()).toBe(true);
    fireEvent.change(tokenForm.getByLabelText("Tokens per month"), {
      target: { value: "300" },
    });
    fireEvent.click(tokenForm.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(
        requests.some((r) =>
          r.path.endsWith(`/budgets/workspaces/${WORKSPACE}`),
        ),
      ).toBe(true),
    );
  });

  it("sets and removes currency budgets beside the token budgets", async () => {
    const requests = renderApp(
      api((r) =>
        r.method === "PUT" || r.method === "DELETE" ? noContent() : undefined,
      ),
      "/admin/llm/settings",
    );

    fireEvent.mouseDown(await screen.findByRole("tab", { name: "Budgets" }), { button: 0 });
    const panel = await screen.findByRole("tabpanel", { name: "Budgets" });
    fireEvent.click(await within(panel).findByRole("button", { name: "Edit limits" }));
    const installation = within(await screen.findByRole("dialog", { name: "Edit limits" }));
    fireEvent.change(installation.getByLabelText("Currency"), {
      target: { value: "eur" },
    });
    fireEvent.change(installation.getByLabelText("Amount"), {
      target: { value: "50" },
    });
    fireEvent.click(installation.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(
        requests.find((r) => r.path.endsWith("/budgets/installation/cost"))
          ?.body,
      ).toEqual({ currency: "EUR", amount: "50" }),
    );

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    const menu = within(panel).getByRole("button", { name: "Actions for Core" });
    fireEvent.keyDown(menu, { key: "Enter" });
    fireEvent.click(await screen.findByRole("menuitem", { name: "Edit limits" }));
    const workspace = within(await screen.findByRole("dialog", { name: "Edit limits" }));
    fireEvent.change(workspace.getByLabelText("Amount"), {
      target: { value: "7.5" },
    });
    fireEvent.click(workspace.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(
        requests.find(
          (r) =>
            r.method === "PUT" &&
            r.path.endsWith(`/budgets/workspaces/${WORKSPACE}/cost`),
        )?.body,
      ).toEqual({ currency: "USD", amount: "7.5" }),
    );

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    fireEvent.keyDown(menu, { key: "Enter" });
    fireEvent.click(await screen.findByRole("menuitem", { name: "Remove limits" }));
    const confirm = within(await screen.findByRole("dialog", { name: "Remove the limits for Core?" }));
    fireEvent.click(confirm.getByRole("button", { name: "Remove limits" }));
    await waitFor(() =>
      expect(requests.some((r) => r.method === "DELETE" && r.path.endsWith("/cost"))).toBe(true),
    );
  });

  it("shows usage per Workspace and per user and filters by month", async () => {
    const requests = renderApp(api(), "/admin/llm/settings");

    fireEvent.mouseDown(await screen.findByRole("tab", { name: "Usage" }), { button: 0 });
    const perWorkspace = await screen.findByRole("table", {
      name: "Usage per Workspace",
    });
    expect(within(perWorkspace).getByText("Core")).toBeInTheDocument();
    const perUser = screen.getByRole("table", { name: "Usage per user" });
    expect(within(perUser).getByText("Root Admin")).toBeInTheDocument();
    expect(screen.getAllByTitle("3,000,000 tokens")).toHaveLength(3);
    expect(screen.getAllByTitle("400,000 tokens")).toHaveLength(3);
    expect(screen.getAllByText("3M")).toHaveLength(3);
    expect(screen.getAllByText("400K")).toHaveLength(3);
    expect(screen.getByText("68% of the 5M budget")).toHaveAttribute("title", "5,000,000 tokens");

    fireEvent.change(screen.getByLabelText("Month"), {
      target: { value: "2025-12" },
    });
    await waitFor(() =>
      expect(requests.some((r) => r.query.month === "2025-12")).toBe(true),
    );
  });

  it("shows cost as unknown, not zero, for a model without a price", async () => {
    renderApp(api(), "/admin/llm/settings");

    fireEvent.mouseDown(await screen.findByRole("tab", { name: "Usage" }), { button: 0 });
    const perWorkspace = await screen.findByRole("table", {
      name: "Usage per Workspace",
    });
    expect(within(perWorkspace).getByText("Unknown")).toBeInTheDocument();
  });

  it("shows known cost per currency", async () => {
    const priced = {
      ...TOTALS,
      cost: {
        amounts: [{ currency: "USD", amount: "3.420000" }],
        unpriced_calls: 0,
      },
    };
    const usage = {
      ...USAGE,
      totals: priced,
      workspaces: [{ ...USAGE.workspaces[0], totals: priced }],
    };
    renderApp(
      (r) => (r.path === "/api/v1/admin/llm/usage" ? json(usage) : api()(r)),
      "/admin/llm/settings",
    );

    fireEvent.mouseDown(await screen.findByRole("tab", { name: "Usage" }), { button: 0 });
    const perWorkspace = await screen.findByRole("table", {
      name: "Usage per Workspace",
    });
    expect(within(perWorkspace).getByText("3.42 USD")).toBeInTheDocument();
  });

  it("lists, saves and removes model prices", async () => {
    const requests = renderApp(
      api((r) =>
        r.path === "/api/v1/admin/llm/prices" && r.method !== "GET"
          ? r.method === "DELETE"
            ? noContent()
            : json({ prices: [PRICE] })
          : undefined,
      ),
      "/admin/llm/settings",
    );

    fireEvent.mouseDown(await screen.findByRole("tab", { name: "Prices" }), { button: 0 });
    const table = await screen.findByRole("table", { name: "Model prices" });
    expect(within(table).getByText("big")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Add price" }));
    const form = within(await screen.findByRole("dialog", { name: "Set price" }));
    fireEvent.change(form.getByLabelText("Model"), {
      target: { value: "small" },
    });
    fireEvent.change(form.getByLabelText("Input"), {
      target: { value: "1" },
    });
    fireEvent.change(form.getByLabelText("Output"), {
      target: { value: "2" },
    });
    fireEvent.change(form.getByLabelText("Cached input"), {
      target: { value: "0.5" },
    });
    fireEvent.click(form.getByRole("button", { name: "Save price" }));
    await waitFor(() =>
      expect(
        requests.some(
          (r) =>
            r.method === "PUT" &&
            r.path === "/api/v1/admin/llm/prices" &&
            (r.body as { model_name: string }).model_name === "small",
        ),
      ).toBe(true),
    );

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    fireEvent.keyDown(within(table).getByRole("button", { name: "Actions for big" }), { key: "Enter" });
    fireEvent.click(await screen.findByRole("menuitem", { name: "Remove price" }));
    await waitFor(() =>
      expect(
        requests.some(
          (r) => r.method === "DELETE" && r.query.model_name === "big",
        ),
      ).toBe(true),
    );
  });
});
