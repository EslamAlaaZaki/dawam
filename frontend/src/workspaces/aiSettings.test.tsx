import { fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { Me } from "../api/queries";
import type { WorkspaceAiSettings } from "../api/workspaceAi";
import type { Workspace, WorkspaceRole } from "../api/workspaces";
import { openSettings } from "../test/settingsDialog";
import {
  apiError,
  json,
  renderApp,
  setCsrfCookie,
  type ApiRequest,
} from "../test/renderApp";
import { selectOption } from "../test/selectOption";

const WORKSPACE_ID = "11111111-1111-4111-8111-111111111111";
const PATH = `/workspaces/${WORKSPACE_ID}`;
const AI = `/api/v1/workspaces/${WORKSPACE_ID}/ai-settings`;

const ADA: Me = {
  id: "8d6f1c1e-1f43-4c1b-9b8f-5a1f2b3c4d5e",
  email: "ada@example.com",
  display_name: "Ada Lovelace",
  system_role: "user",
  must_change_password: false,
};

const BIG = "aaaaaaaa-0000-4000-8000-000000000001";
const SMALL = "aaaaaaaa-0000-4000-8000-000000000002";
const RERANK = "aaaaaaaa-0000-4000-8000-000000000009";
const EMBED = "aaaaaaaa-0000-4000-8000-000000000003";
const LOCAL = "aaaaaaaa-0000-4000-8000-000000000004";
const VISION = "aaaaaaaa-0000-4000-8000-000000000005";

function choice(id: string, name: string, internal = false) {
  return { id, name, provider_name: internal ? "Local" : "Cloud", internal };
}

function chosen(id: string, name: string, isDefault: boolean) {
  return { ...choice(id, name), is_default: isDefault, limited: false, reasoning: false };
}

function workspace(role: WorkspaceRole): Workspace {
  return {
    id: WORKSPACE_ID,
    name: "Retail DW",
    description: "",
    domain: "",
    role,
    permissions:
      role === "owner"
        ? ["workspace.edit", "workspace.leave", "workspace.view", "assistant.ask"]
        : ["workspace.leave", "workspace.view"],
    status: "active",
    archived_at: null,
    version: 1,
    created_at: "2026-01-05T09:00:00Z",
    updated_at: "2026-01-05T09:00:00Z",
  };
}

/** The Workspace uses Big (default) and Small as agent models, Small for light tasks. */
function settings(
  over: Partial<WorkspaceAiSettings> = {},
): WorkspaceAiSettings {
  return {
    internal_only: false,
    share_profiles: false,
    share_documents: false,
    share_samples: false,
    auto_retrieve: false,
    agent_models: [chosen(BIG, "Big", true), chosen(SMALL, "Small", false)],
    active_ai_jobs: 0,
    light_models: [chosen(SMALL, "Small", true)],
    light_features: [
      {
        key: "conversation_compaction",
        name: "Conversation compaction",
        description: "Summarises the oldest turns.",
        enabled: true,
      },
    ],
    embedding_model: chosen(EMBED, "Embed-1", true),
    embedding_rebuilding: false,
    vision_model: null,
    rerank_model: null,
    choices: {
      agent: [
        choice(BIG, "Big"),
        choice(LOCAL, "Local", true),
        choice(SMALL, "Small"),
      ],
      light: [choice(SMALL, "Small")],
      embedding: [choice(EMBED, "Embed-1")],
      vision: [choice(VISION, "Qwen-VL", true)],
      rerank: [choice(RERANK, "bge-reranker-v2-m3", true)],
    },
    internal_agent_available: true,
    banner: false,
    ...over,
  };
}

function backend(
  role: WorkspaceRole,
  handle: (r: ApiRequest) => Response | undefined,
  status: Workspace["status"] = "active",
) {
  return (r: ApiRequest) => {
    switch (`${r.method} ${r.path}`) {
      case "GET /api/v1/me":
        return json(ADA);
      case `GET /api/v1/workspaces/${WORKSPACE_ID}`:
        return json({ ...workspace(role), status });
      case "GET /api/v1/workspaces":
        return json({ items: [], next_cursor: null });
      case `GET /api/v1/workspaces/${WORKSPACE_ID}/members`:
        return json({ items: [] });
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

describe("the Workspace AI settings card", () => {
  it("shows the Workspace Models read-only to non-owners", async () => {
    renderApp(
      backend("viewer", (r) =>
        r.method === "GET" && r.path === AI ? json(settings()) : undefined,
      ),
      PATH,
    );

    await openSettings("AI models");
    const card = await screen.findByRole("region", { name: "AI models" });
    const agents = within(card).getByRole("group", { name: "Agent models" });
    expect(within(agents).getByText("Big").closest("li")).toHaveTextContent("Default");
    expect(within(agents).getByText("Small").closest("li")).not.toHaveTextContent("Default");
    const lights = within(card).getByRole("group", { name: "Light models" });
    expect(within(lights).getByText("Small").closest("li")).toHaveTextContent("Default");
    expect(card).toHaveTextContent("Embedding modelEmbed-1");
    expect(card).toHaveTextContent("Only owners can choose the models.");
    expect(
      within(card).queryByRole("button", { name: "Save" }),
    ).not.toBeInTheDocument();
  });

  it("lists the light-role features, off when no light model is assigned", async () => {
    const off = settings({
      light_models: [],
      light_features: [
        {
          key: "conversation_compaction",
          name: "Conversation compaction",
          description: "Summarises the oldest turns.",
          enabled: false,
        },
      ],
    });
    renderApp(
      backend("owner", (r) =>
        r.method === "GET" && r.path === AI ? json(off) : undefined,
      ),
      PATH,
    );

    await openSettings("AI models");
    const card = await screen.findByRole("form", { name: "AI models" });
    const features = within(card).getByRole("region", {
      name: "Light-role features",
    });
    expect(features).toHaveTextContent("Conversation compaction");
    expect(features).toHaveTextContent("Off");
  });

  it("is read-only in an archived Workspace, for owners too", async () => {
    renderApp(
      backend(
        "owner",
        (r) =>
          r.method === "GET" && r.path === AI ? json(settings()) : undefined,
        "archived",
      ),
      PATH,
    );

    await openSettings("AI models");
    const card = await screen.findByRole("region", { name: "AI models" });
    expect(card).toHaveTextContent("archived");
    expect(within(card).queryByRole("checkbox")).not.toBeInTheDocument();
  });

  it("lets an owner choose agent and light models with a default each, and the embedding model", async () => {
    let current = settings();
    const requests = renderApp(
      backend("owner", (r) => {
        if (r.path !== AI) {
          return undefined;
        }
        if (r.method === "PUT") {
          current = settings({
            agent_models: [chosen(SMALL, "Small", true)],
            light_models: [],
            embedding_model: null,
          });
        }
        return json(current);
      }),
      PATH,
    );

    await openSettings("AI models");
    const card = await screen.findByRole("form", { name: "AI models" });
    const agents = within(card).getByRole("group", { name: "Agent models" });
    const picker = within(agents).getByRole("button", { name: "Models" });
    expect(picker).toHaveTextContent("Big · Default");
    fireEvent.keyDown(picker, { key: "ArrowDown" });
    const big = await screen.findByRole("checkbox", { name: /^Big/ });
    expect(big).toHaveFocus();
    fireEvent.keyDown(big, { key: "ArrowDown" });
    expect(screen.getByRole("checkbox", { name: /^Local/ })).toHaveFocus();
    fireEvent.click(screen.getByRole("button", { name: "Set Small as default" }));
    fireEvent.click(big);
    fireEvent.keyDown(big, { key: "Escape" });
    const lights = within(card).getByRole("group", { name: "Light models" });
    const lightPicker = within(lights).getByRole("button", { name: "Models" });
    fireEvent.click(lightPicker);
    const light = await screen.findByRole("checkbox", { name: /^Small/ });
    fireEvent.keyDown(light, { key: " " });
    fireEvent.keyDown(light, { key: "Escape" });
    expect(lights).toHaveTextContent("the light-role features are off");
    selectOption(within(card).getByLabelText("Embedding model"), "None: document search matches text only");
    fireEvent.click(within(card).getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(requests.find((r) => r.method === "PUT")?.body).toEqual({
      internal_only: false,
      agent_model_ids: [SMALL],
      default_agent_model_id: SMALL,
      light_model_ids: [],
      default_light_model_id: null,
      embedding_model_id: null,
      vision_model_id: null,
      rerank_model_id: null,
    });
  });

  it("keeps the Workspace readable and disables the Assistant when AI is off", async () => {
    renderApp(backend("viewer", (r) =>
      r.path === AI ? json(settings({ agent_models: [], light_models: [] })) : undefined,
    ), PATH);

    expect(await screen.findByText("No registered model")).toBeInTheDocument();
    const assistant = screen.getByRole("button", { name: "Assistant" });
    expect(assistant).toBeDisabled();
    const trigger = assistant.closest("[tabindex='0']") as HTMLElement;
    trigger.focus();
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      "AI is off: this Workspace has no agent model.",
    );
  });

  it("opens the Assistant from a job link with message sending disabled", async () => {
    renderApp(backend("owner", (r) =>
      r.path === AI ? json(settings({ agent_models: [], light_models: [] })) : undefined,
    ), `${PATH}?job=99999999-9999-4999-8999-999999999999`);

    expect(await screen.findByPlaceholderText("AI is off: this Workspace has no agent model.")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
    const showConversations = screen.queryByRole("button", { name: "Show conversations" });
    if (showConversations) fireEvent.click(showConversations);
    expect(screen.getByRole("button", { name: "New conversation" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Close Assistant" })).toBeInTheDocument();
  });

  it("warns about active AI jobs before saving the last agent model's removal", async () => {
    let current = settings();
    let saves = 0;
    const requests = renderApp(backend("owner", (r) => {
      if (r.path !== AI) return undefined;
      if (r.method === "PUT") {
        saves++;
        if (saves === 1) {
          return json({ error: {
            code: "ai_jobs_changed",
            message: "The number of AI jobs increased.",
            details: { active_ai_jobs: 2 },
          } }, 409);
        }
        current = settings({ agent_models: [], light_models: [] });
      }
      return json(current);
    }), PATH);

    await openSettings("AI models");
    const card = await screen.findByRole("form", { name: "AI models" });
    const agents = within(card).getByRole("group", { name: "Agent models" });
    fireEvent.click(within(agents).getByRole("button", { name: "Models" }));
    fireEvent.click(await screen.findByRole("checkbox", { name: /^Big/ }));
    const small = screen.getByRole("checkbox", { name: /^Small/ });
    fireEvent.click(small);
    fireEvent.keyDown(small, { key: "Escape" });

    const lights = within(card).getByRole("group", { name: "Light models" });
    expect(within(lights).getByRole("button", { name: "Models" })).toBeDisabled();
    expect(within(card).getByLabelText("Vision model")).toBeDisabled();
    expect(within(card).getByLabelText("Rerank model")).toBeDisabled();
    expect(within(card).getByLabelText("Embedding model")).toBeEnabled();
    fireEvent.click(within(card).getByRole("button", { name: "Save" }));
    const confirm = await screen.findByRole("dialog", { name: "Turn AI off in this Workspace?" });
    expect(confirm).toHaveTextContent("This cancels 2 AI jobs");
    expect(requests.filter((r) => r.method === "PUT")).toHaveLength(1);
    fireEvent.click(within(confirm).getByRole("button", { name: "Turn AI off and cancel jobs" }));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(requests.filter((r) => r.method === "PUT").at(-1)?.body).toMatchObject({
      confirmed_ai_job_count: 2,
      agent_model_ids: [],
      light_model_ids: [],
      vision_model_id: null,
      rerank_model_id: null,
      embedding_model_id: EMBED,
    });
  });

  it("lets an owner choose the vision model that reads scanned pages", async () => {
    const requests = renderApp(
      backend("owner", (r) => (r.path === AI ? json(settings()) : undefined)),
      PATH,
    );

    await openSettings("AI models");
    const card = await screen.findByRole("form", { name: "AI models" });
    const picker = within(card).getByLabelText("Vision model");
    expect(picker).toHaveTextContent("None: the self-hosted OCR engine reads scanned pages");
    expect(card).toHaveTextContent(
      "only when the Workspace shares documents",
    );
    selectOption(picker, "Qwen-VL (Local)");
    fireEvent.click(within(card).getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(requests.find((r) => r.method === "PUT")?.body).toMatchObject({
      vision_model_id: VISION,
    });
  });

  it("lets an owner choose the rerank model that reorders search results", async () => {
    const requests = renderApp(
      backend("owner", (r) => (r.path === AI ? json(settings()) : undefined)),
      PATH,
    );

    await openSettings("AI models");
    const card = await screen.findByRole("form", { name: "AI models" });
    const picker = within(card).getByLabelText("Rerank model");
    expect(picker).toHaveTextContent("None: search results keep their fused order");
    selectOption(picker, "bge-reranker-v2-m3 (Local)");
    fireEvent.click(within(card).getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(requests.find((r) => r.method === "PUT")?.body).toMatchObject({
      rerank_model_id: RERANK,
    });
  });

  it("shows the vision model read-only to non-owners", async () => {
    renderApp(
      backend("viewer", (r) =>
        r.method === "GET" && r.path === AI
          ? json(settings({ vision_model: chosen(VISION, "Qwen-VL", true) }))
          : undefined,
      ),
      PATH,
    );

    await openSettings("AI models");
    const card = await screen.findByRole("region", { name: "AI models" });
    expect(card).toHaveTextContent("Vision modelQwen-VL");
  });

  it("offers an internal-only Workspace internal models only", async () => {
    renderApp(
      backend("owner", (r) =>
        r.method === "GET" && r.path === AI
          ? json(
              settings({
                internal_only: true,
                agent_models: [
                  { ...chosen(LOCAL, "Local", true), internal: true },
                ],
                light_models: [],
              }),
            )
          : undefined,
      ),
      PATH,
    );

    await openSettings("AI models");
    const card = await screen.findByRole("form", { name: "AI models" });
    const agents = within(card).getByRole("group", { name: "Agent models" });
    fireEvent.click(within(agents).getByRole("button", { name: "Models" }));
    expect(await screen.findByRole("checkbox")).toHaveAccessibleName("Local Local");
    expect(card).toHaveTextContent("only internal models are offered");
  });

  it("says while the documents are embedded again with a new model", async () => {
    renderApp(
      backend("owner", (r) =>
        r.method === "GET" && r.path === AI
          ? json(settings({ embedding_rebuilding: true }))
          : undefined,
      ),
      PATH,
    );

    await openSettings("AI models");
    const card = await screen.findByRole("form", { name: "AI models" });
    const picker = within(card).getByLabelText("Embedding model");
    expect(picker).toBeEnabled();
    expect(picker).toHaveTextContent("Embed-1");
    expect(card).toHaveTextContent("being embedded again with this model");
  });

  it("shows why a choice was refused", async () => {
    renderApp(
      backend("owner", (r) => {
        if (r.path !== AI) {
          return undefined;
        }
        return r.method === "PUT"
          ? apiError(
              422,
              "model_not_allowed",
              "An internal-only Workspace uses only models on internal providers.",
            )
          : json(settings());
      }),
      PATH,
    );

    await openSettings("AI models");
    const card = await screen.findByRole("form", { name: "AI models" });
    fireEvent.click(within(card).getByRole("button", { name: "Save" }));

    expect(
      await within(card).findByText(/only models on internal providers/),
    ).toBeInTheDocument();
  });

  describe("internal-only switch", () => {
    async function ownerForm(over: Partial<WorkspaceAiSettings> = {}) {
      const requests = renderApp(
        backend("owner", (r) =>
          r.path === AI
            ? r.method === "PUT"
              ? json(settings(over))
              : json(settings(over))
            : undefined,
        ),
        PATH,
      );
      await openSettings("AI models");
      const card = await screen.findByRole("form", { name: "AI models" });
      return { requests, card };
    }

    it("turns on after a confirmation, replacing external models in the same save", async () => {
      const { requests, card } = await ownerForm();
      fireEvent.click(
        within(card).getByRole("switch", { name: "Use internal providers only" }),
      );
      const dialog = await screen.findByRole("dialog");
      expect(dialog).toHaveTextContent("Only internal models are offered");
      expect(dialog).toHaveTextContent("SearXNG");
      fireEvent.click(within(dialog).getByRole("button", { name: "Turn on" }));

      expect(within(card).getByRole("switch")).toBeChecked();
      const agents = within(card).getByRole("group", { name: "Agent models" });
      fireEvent.click(within(agents).getByRole("button", { name: "Models" }));
      const local = await screen.findByRole("checkbox", { name: /^Local/ });
      fireEvent.click(local);
      fireEvent.keyDown(local, { key: "Escape" });
      selectOption(within(card).getByLabelText("Embedding model"), "None: document search matches text only");
      fireEvent.click(within(card).getByRole("button", { name: "Save" }));

      expect(await screen.findByText("Saved.")).toBeInTheDocument();
      expect(requests.find((r) => r.method === "PUT")?.body).toMatchObject({
        internal_only: true,
        agent_model_ids: [LOCAL],
        default_agent_model_id: LOCAL,
        light_model_ids: [],
        embedding_model_id: null,
      });
    });

    it("cancelling the confirmation changes nothing", async () => {
      const { card } = await ownerForm();
      fireEvent.click(within(card).getByRole("switch"));
      const dialog = await screen.findByRole("dialog");
      fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
      expect(within(card).getByRole("switch")).not.toBeChecked();
    });

    it("turns off after a warning", async () => {
      const { requests, card } = await ownerForm({
        internal_only: true,
        agent_models: [{ ...chosen(LOCAL, "Local", true), internal: true }],
        light_models: [],
        embedding_model: null,
      });
      fireEvent.click(within(card).getByRole("switch"));
      const dialog = await screen.findByRole("dialog");
      expect(dialog).toHaveTextContent(
        "Data from this Workspace may be sent to external providers.",
      );
      fireEvent.click(within(dialog).getByRole("button", { name: "Turn off" }));
      fireEvent.click(within(card).getByRole("button", { name: "Save" }));

      expect(await screen.findByText("Saved.")).toBeInTheDocument();
      expect(requests.find((r) => r.method === "PUT")?.body).toMatchObject({
        internal_only: false,
      });
    });

    it("cannot be turned on without an internal agent model, and says why", async () => {
      const { card } = await ownerForm({ internal_agent_available: false });
      expect(within(card).getByRole("switch")).toBeDisabled();
      expect(card).toHaveTextContent(
        "Register and test an internal agent model first",
      );
    });

    it("shows a refusal inline", async () => {
      const requests = renderApp(
        backend("owner", (r) => {
          if (r.path !== AI) {
            return undefined;
          }
          return r.method === "PUT"
            ? apiError(
                422,
                "no_internal_model",
                "Needs an internal agent model.",
              )
            : json(settings());
        }),
        PATH,
      );
      void requests;
      await openSettings("AI models");
      const card = await screen.findByRole("form", { name: "AI models" });
      fireEvent.click(within(card).getByRole("switch"));
      const dialog = await screen.findByRole("dialog");
      fireEvent.click(within(dialog).getByRole("button", { name: "Turn on" }));
      fireEvent.click(within(card).getByRole("button", { name: "Save" }));
      expect(
        await within(card).findByText("Needs an internal agent model."),
      ).toBeInTheDocument();
    });

    it("is read-only for editors and for an archived Workspace", async () => {
      renderApp(
        backend("editor", (r) =>
          r.path === AI ? json(settings({ internal_only: true })) : undefined,
        ),
        PATH,
      );
      await openSettings("AI models");
      const card = await screen.findByRole("region", { name: "AI models" });
      const internal = within(card).getByRole("region", { name: "Internal-only" });
      expect(within(internal).getByText("On")).toBeInTheDocument();
      expect(within(card).queryByRole("switch")).not.toBeInTheDocument();
    });

    it("turning it on and off again restores the saved picks", async () => {
      const { card } = await ownerForm();
      for (const label of ["Turn on", "Turn off"]) {
        fireEvent.click(within(card).getByRole("switch"));
        const dialog = await screen.findByRole("dialog");
        fireEvent.click(within(dialog).getByRole("button", { name: label }));
      }
      const agents = within(card).getByRole("group", { name: "Agent models" });
      expect(within(agents).getByRole("button", { name: "Models" })).toHaveTextContent("Big · Default");
      expect(within(card).getByLabelText("Embedding model")).toHaveTextContent("Embed-1");
    });

    it("is read-only in an archived Workspace", async () => {
      renderApp(
        backend(
          "owner",
          (r) =>
            r.path === AI ? json(settings({ internal_only: true })) : undefined,
          "archived",
        ),
        PATH,
      );
      await openSettings("AI models");
      const card = await screen.findByRole("region", { name: "AI models" });
      const internal = within(card).getByRole("region", { name: "Internal-only" });
      expect(within(internal).getByText("On")).toBeInTheDocument();
      expect(within(card).queryByRole("switch")).not.toBeInTheDocument();
    });
  });
});
