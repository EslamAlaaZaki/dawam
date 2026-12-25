import { focusManager } from "@tanstack/react-query";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, assert, beforeEach, describe, expect, it } from "vitest";

import type { LlmModel, LlmProvider } from "../api/llm";
import type { LlmFallbackRole } from "../api/llmFallbacks";
import type { Me } from "../api/queries";
import {
  json,
  apiError,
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

const LONG_NAME = "openrouter/deepseek/deepseek-v4-pro-instruct-2026-10-15:free";

function model(
  id: string,
  name: string,
  test_ok: boolean | null,
  roles: LlmModel["roles"] = ["agent"],
): LlmModel {
  return {
    id,
    provider_id: "p1",
    name,
    roles,
    context_window: null,
    tool_calling: null,
    streaming: null,
    json_schema: null,
    embedding_dimension: null,
    dimension_warning: null,
    limited: false,
    test_ok,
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
  };
}

const PROVIDER: LlmProvider = {
  id: "p1",
  name: "Local vLLM",
  adapter: "openai_compatible",
  base_url: "http://vllm:8000/v1",
  has_api_key: false,
  internal: true,
  timeout_seconds: 60,
  models: [
    model("m1", "primary", true),
    model("m2", "backup-a", true),
    model("m4", "untested", null),
    model("m5", "failed", false),
    model("m6", "light-backup", true, ["light"]),
  ],
  created_at: "2026-01-05T09:00:00Z",
  updated_at: "2026-01-05T09:00:00Z",
};

const EXTERNAL_PROVIDER: LlmProvider = {
  ...PROVIDER,
  id: "p2",
  name: "OpenRouter",
  internal: false,
  models: [{ ...model("m3", LONG_NAME, true), provider_id: "p2" }],
};

type Orders = Record<LlmFallbackRole, string[]>;
type Put = { role: LlmFallbackRole; model_ids: string[] };

function api(state: Orders, puts: Put[], failLight = false) {
  const list = () =>
    json({
      roles: [
        { role: "agent", model_ids: state.agent },
        { role: "light", model_ids: state.light },
      ],
    });
  return (r: ApiRequest) => {
    if (r.path === "/api/v1/me") return json(ROOT);
    if (r.path === "/api/v1/admin/llm/providers")
      return json({ items: [PROVIDER, EXTERNAL_PROVIDER] });
    if (r.path === "/api/v1/admin/llm/setup")
      return json({
        complete: true,
        has_agent_model: true,
        has_tested_agent_model: true,
        has_internal_agent_model: true,
      });
    if (r.path === "/api/v1/admin/llm/fallbacks") return list();
    if (r.path.startsWith("/api/v1/admin/llm/fallbacks/") && r.method === "PUT") {
      const role = r.path.endsWith("/agent") ? "agent" : "light";
      const body = r.body as { model_ids: string[] };
      puts.push({ role, ...body });
      if (role === "light" && failLight) {
        failLight = false;
        return apiError(422, "invalid_fallback_model", "Could not save the light order.");
      }
      state[role] = body.model_ids;
      return list();
    }
    return undefined;
  };
}

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => {
  focusManager.setFocused(undefined);
  clearCookie();
});

describe("fallback models", () => {
  it("shows the fixed first model and full backup names and offers only eligible models", async () => {
    renderApp(api({ agent: ["m2", "m3"], light: [] }, []), "/admin/llm");
    await openTab("Fallback models");
    const agent = await roleSection("Agent");
    const light = await roleSection("Light");

    const rows = agent.getAllByRole("listitem");
    const [first, backup1, backup2] = rows;
    assert(first && backup1 && backup2);
    expect(rows).toHaveLength(3);
    expect(first).toHaveTextContent("The model each Workspace picked");
    expect(within(first).queryByRole("button")).not.toBeInTheDocument();
    expect(backup1).toHaveTextContent("Backup 1");
    expect(backup1).toHaveTextContent("Internal");
    expect(backup2).toHaveTextContent("Backup 2");
    expect(backup2).toHaveTextContent("External");
    expect(within(backup2).getByText(LONG_NAME)).toHaveClass("font-mono", "wrap-anywhere");
    expect(within(backup2).getByTitle(`${LONG_NAME} (OpenRouter)`)).toBeInTheDocument();
    expect(light.getByText("No backup: if the first model fails, the answer fails.")).toBeInTheDocument();
    const picker = agent.getByRole("combobox");
    expect(picker).toHaveTextContent("Add a backup");
    fireEvent.click(picker);
    const options = screen.getAllByRole("option").map((o) => o.textContent);
    expect(options).toEqual(["primary (internal)"]);
  });

  it("adds, reorders and removes in a draft and saves only the changed role after switching tabs", async () => {
    const puts: Put[] = [];
    renderApp(api({ agent: ["m1", "m2"], light: [] }, puts), "/admin/llm");
    await openTab("Fallback models");
    const agent = await roleSection("Agent");

    selectOption(agent.getByRole("combobox"), `${LONG_NAME} (external)`);
    fireEvent.click(agent.getByRole("button", { name: `Move ${LONG_NAME} up` }));
    expect(agent.getAllByRole("listitem")[2]).toHaveTextContent(LONG_NAME);
    fireEvent.click(agent.getByRole("button", { name: "Take primary out" }));
    expect(puts).toEqual([]);

    await openTab(/^Models/);
    await openTab("Fallback models");
    expect((await roleSection("Agent")).getAllByRole("listitem")[1]).toHaveTextContent(LONG_NAME);
    const save = screen.getByRole("button", { name: "Save" });
    fireEvent.click(save);
    await waitFor(() => expect(puts).toEqual([{ role: "agent", model_ids: ["m3", "m2"] }]));
    await waitFor(() => expect(save).toBeDisabled());
  });

  it("keeps a successful role and retries only the role whose save failed", async () => {
    const puts: Put[] = [];
    renderApp(api({ agent: ["m2"], light: [] }, puts, true), "/admin/llm");
    await openTab("Fallback models");
    const agent = await roleSection("Agent");
    const light = await roleSection("Light");
    selectOption(agent.getByRole("combobox"), "primary (internal)");
    selectOption(light.getByRole("combobox"), "light-backup (internal)");

    const save = screen.getByRole("button", { name: "Save" });
    fireEvent.click(save);
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not save the light order.");
    expect(puts).toEqual([
      { role: "agent", model_ids: ["m2", "m1"] },
      { role: "light", model_ids: ["m6"] },
    ]);
    expect(agent.getByText("primary")).toBeInTheDocument();
    expect(light.getByText("light-backup")).toBeInTheDocument();
    expect(light.getByText("No other tested model has this role.")).toBeInTheDocument();
    fireEvent.click(save);
    await waitFor(() => expect(save).toBeDisabled());
    expect(puts.slice(2)).toEqual([{ role: "light", model_ids: ["m6"] }]);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("keeps the saved order when an older refresh finishes after Save", async () => {
    const puts: Put[] = [];
    const reply = api({ agent: ["m2"], light: [] }, puts);
    let resolveOlder!: (response: Response) => void;
    const older = new Promise<Response>((resolve) => {
      resolveOlder = resolve;
    });
    let reads = 0;
    renderApp((request) => {
      if (request.path === "/api/v1/admin/llm/fallbacks" && ++reads === 2) {
        return older;
      }
      return reply(request);
    }, "/admin/llm");
    await openTab("Fallback models");
    const agent = await roleSection("Agent");
    selectOption(agent.getByRole("combobox"), "primary (internal)");

    refreshOnFocus();
    await waitFor(() => expect(reads).toBe(2));
    const save = screen.getByRole("button", { name: "Save" });
    fireEvent.click(save);
    await waitFor(() => expect(save).toBeDisabled());
    expect(puts).toEqual([{ role: "agent", model_ids: ["m2", "m1"] }]);

    await act(async () => {
      resolveOlder(json({ roles: [{ role: "agent", model_ids: ["m2"] }, { role: "light", model_ids: [] }] }));
    });
    // React Query batches observer notifications on the next task.
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));
    expect(agent.getByText("primary")).toBeInTheDocument();
  });

  it("preserves the draft when background refreshes fail", async () => {
    const reply = api({ agent: ["m2"], light: [] }, []);
    let failRefresh = false;
    renderApp((request) => {
      if (failRefresh && ["/api/v1/admin/llm/fallbacks", "/api/v1/admin/llm/providers"].includes(request.path)) {
        return apiError(500, "unavailable", "Try again later.");
      }
      return reply(request);
    }, "/admin/llm");
    await openTab("Fallback models");
    const agent = await roleSection("Agent");
    selectOption(agent.getByRole("combobox"), "primary (internal)");

    failRefresh = true;
    refreshOnFocus();
    expect(await screen.findByText("Could not load the providers: Try again later.")).toBeInTheDocument();
    expect(await screen.findByText("Could not refresh the fallback models: Try again later.")).toBeInTheDocument();
    expect(agent.getByText("primary")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });

  it("marks stale entries and explains how each can be fixed", async () => {
    renderApp(api({ agent: ["m4", "m5", "m6"], light: [] }, []), "/admin/llm");
    await openTab("Fallback models");
    const agent = await roleSection("Agent");

    expect(agent.getAllByRole("note").map((note) => note.textContent)).toEqual([
      "untested is skipped because it has not been tested. Test it on the Models tab, or take it out.",
      "failed is skipped because its last test failed. Test it again on the Models tab, or take it out.",
      "light-backup is skipped because it no longer has this role. Enable the role on the Models tab, or take it out.",
    ]);
    expect(agent.getByTitle("failed (Local vLLM)")).toHaveClass("line-through");
  });
});

function refreshOnFocus() {
  act(() => {
    focusManager.setFocused(false);
    focusManager.setFocused(true);
  });
}

async function openTab(name: string | RegExp) {
  fireEvent.mouseDown(await screen.findByRole("tab", { name }), { button: 0 });
}

async function roleSection(role: string) {
  return within(await screen.findByRole("region", { name: `${role} fallback models` }));
}
