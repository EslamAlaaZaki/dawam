import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { splitFrames } from "../api/assistant";
import type { ChatMessage, ConversationDetail, Run } from "../api/assistant";
import type { Me } from "../api/queries";
import type { Workspace } from "../api/workspaces";
import { openMenu } from "../test/menus";
import {
  CSRF_TOKEN,
  json,
  noContent,
  renderApp,
  setCsrfCookie,
  type ApiRequest,
} from "../test/renderApp";

const WORKSPACE_ID = "11111111-1111-4111-8111-111111111111";
const CONVERSATION_ID = "66666666-6666-4666-8666-666666666666";
const PATH = `/workspaces/${WORKSPACE_ID}`;
const API = `/api/v1/workspaces/${WORKSPACE_ID}`;
const ASSISTANT = `${API}/assistant/conversations`;

const ADA: Me = {
  id: "8d6f1c1e-1f43-4c1b-9b8f-5a1f2b3c4d5e",
  email: "ada@example.com",
  display_name: "Ada Lovelace",
  system_role: "user",
  must_change_password: false,
};

function workspace(status: Workspace["status"] = "active"): Workspace {
  return {
    id: WORKSPACE_ID,
    name: "Retail DW",
    description: "",
    domain: "",
    role: "viewer",
    permissions: ["assistant.ask", "workspace.view"],
    status,
    archived_at: null,
    version: 1,
    created_at: "2026-01-05T09:00:00Z",
    updated_at: "2026-01-05T09:00:00Z",
  };
}

const ADA_SENDER = { id: ADA.id, email: ADA.email };

const NEW_CONVERSATION = {
  id: CONVERSATION_ID,
  title: "New conversation",
  shared_with_workspace: false,
  mine: true,
  can_post: true,
  created_at: "2026-01-05T10:00:00Z",
  updated_at: "2026-01-05T10:00:00Z",
  model_id: null,
  effort: null,
};

function run(overrides: Partial<Run> = {}): Run {
  return {
    id: "77777777-7777-4777-8777-777777777777",
    status: "completed",
    tool_calls: [],
    input_tokens: 10,
    output_tokens: 5,
    duration_ms: 120,
    error_code: null,
    error_message: null,
    ...overrides,
  };
}

function frame(event: string, data: unknown): string {
  return `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
}

function sse(frames: string[]): Response {
  return new Response(frames.join(""), {
    headers: { "Content-Type": "text/event-stream" },
  });
}

/** The member's message `content`, answered (or not yet) by `answered`. */
function question(
  content: string,
  answered: Run | null,
  id = "m1",
): ChatMessage {
  return {
    id,
    role: "user",
    content,
    created_at: "2026-01-05T10:00:00Z",
    run: answered,
    sender: ADA_SENDER,
    model: null,
    fell_back: false,
  };
}

function conversationWith(...messages: ChatMessage[]): ConversationDetail {
  return { conversation: NEW_CONVERSATION, messages };
}

/** An answer's stream the test writes to as it goes. */
function pushed() {
  const encoder = new TextEncoder();
  let controller: ReadableStreamDefaultController<Uint8Array> | null = null;
  const stream = new ReadableStream<Uint8Array>({
    start(c) {
      controller = c;
    },
  });
  return {
    response: () =>
      new Response(stream, { headers: { "Content-Type": "text/event-stream" } }),
    push: (chunk: string) => controller?.enqueue(encoder.encode(chunk)),
    finish: (finished: Run) => {
      controller?.enqueue(
        encoder.encode(frame("done", { run: finished, message_id: null })),
      );
      controller?.close();
    },
  };
}

const RUN_ID = "77777777-7777-4777-8777-777777777777";
const JOB_ID = "99999999-9999-4999-8999-999999999999";
const TOOL = {
  name: "get_object",
  arguments: { kind: "kpi" },
  status: "ok",
  duration_ms: 42,
};

interface Options {
  status?: Workspace["status"];
  conversations?: unknown[];
  /** The conversation; a function is asked again on every fetch. */
  detail?: ConversationDetail | (() => ConversationDetail);
  /** The answer's stream (`GET .../stream`). */
  answer?: () => Response | Promise<Response>;
  /** What sending answers; default: 202 with the run's ids. */
  sent?: () => Response;
  retried?: () => Response;
  stopped?: () => void;
  rated?: (body: unknown) => Response;
  job?: Record<string, unknown>;
  answered?: (body: unknown) => Response;
  ai?: Record<string, unknown>;
  hits?: unknown[];
  found?: unknown[];
}

function backend(options: Options = {}) {
  let deleted = false;
  return (r: ApiRequest) => {
    switch (`${r.method} ${r.path}`) {
      case "GET /api/v1/me":
        return json(ADA);
      case `GET ${API}`:
        return json(workspace(options.status));
      case `GET ${API}/members`:
        return json({ items: [] });
      case `GET ${API}/deleted`:
        return json({ systems: [], tables: [] });
      case `GET ${API}/jobs`:
        return json({ items: [], next_cursor: null });
      case `GET ${API}/ai-settings`:
        return options.ai ? json(options.ai) : undefined;
      case `GET ${ASSISTANT}`:
        return json({
          items: (options.conversations ?? []).filter(
            (c) => !(deleted && (c as { id: string }).id === CONVERSATION_ID),
          ),
        });
      case `GET ${API}/files/search`:
        return json({ items: options.found ?? [] });
      case `GET ${ASSISTANT}/search`:
        return json({ items: options.hits ?? [] });
      case `POST ${ASSISTANT}`:
        return json(NEW_CONVERSATION, 201);
      case `GET ${ASSISTANT}/${CONVERSATION_ID}`:
        return json(
          (typeof options.detail === "function"
            ? options.detail()
            : options.detail) ?? { conversation: NEW_CONVERSATION, messages: [] },
        );
      case `POST ${ASSISTANT}/${CONVERSATION_ID}/messages`:
        return options.sent?.() ?? json({ run_id: RUN_ID, message_id: "m" }, 202);
      case `POST ${ASSISTANT}/${CONVERSATION_ID}/retry`:
        return options.retried?.();
      case `GET ${ASSISTANT}/${CONVERSATION_ID}/stream`:
        return options.answer?.();
      case `GET /api/v1/jobs/${JOB_ID}`:
        return json(options.job);
      case `POST /api/v1/jobs/${JOB_ID}/answer`:
        return options.answered?.(r.body);
      case `PUT ${ASSISTANT}/${CONVERSATION_ID}/runs/${RUN_ID}/feedback`:
        return options.rated?.(r.body);
      case `DELETE ${ASSISTANT}/${CONVERSATION_ID}`:
        deleted = true;
        return noContent();
      case `POST ${ASSISTANT}/${CONVERSATION_ID}/stop`:
        options.stopped?.();
        return noContent();
    }
    return undefined;
  };
}

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

/** The Assistant is a side panel behind a button in the Workspace's header. */
async function openAssistant() {
  fireEvent.click(await screen.findByRole("button", { name: "Assistant" }));
}

async function ask(question: string) {
  fireEvent.change(await screen.findByLabelText("Ask the assistant"), {
    target: { value: question },
  });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
}

describe("the assistant's chat panel", () => {
  it("streams the answer as markdown, hides the tools it used and sends the page as context", async () => {
    const requests = renderApp(
      backend({
        answer: () =>
          sse([
            frame("started", { run_id: "r", message_id: "m" }),
            frame("tool", TOOL),
            frame("text", { text: "**Net Revenue** " }),
            frame("text", { text: "is a KPI." }),
            frame("done", {
              run: run({ tool_calls: [TOOL] }),
              message_id: "a",
            }),
          ]),
        detail: {
          conversation: NEW_CONVERSATION,
          messages: [
            {
              id: "m1",
              role: "user",
              content: "What is Net Revenue?",
              created_at: "2026-01-05T10:00:00Z",
              run: run({ tool_calls: [TOOL] }),
              sender: ADA_SENDER,
              model: null,
              fell_back: false,
            },
            {
              id: "m2",
              role: "assistant",
              content: "**Net Revenue** is a KPI.",
              created_at: "2026-01-05T10:00:01Z",
              run: null,
              sender: null,
              model: null,
              fell_back: false,
            },
          ],
        },
      }),
      PATH,
    );
    await openAssistant();

    await ask("What is Net Revenue?");

    // Look the answer up again on every try: the reloaded conversation can render a
    // new list item for it, and the one first found would keep showing "Thinking…".
    const answerItem = () =>
      within(screen.getByRole("list", { name: "Conversation" })).getByRole(
        "listitem",
        { name: /DAWAM/ },
      );
    await waitFor(
      () => expect(answerItem()).toHaveTextContent("Net Revenue is a KPI."),
      { timeout: 5000 },
    );
    expect(within(answerItem()).getByText("Net Revenue").tagName).toBe(
      "STRONG",
    );
    expect(screen.queryByText(/tool used/)).not.toBeInTheDocument();
    expect(screen.queryByText("get_object")).not.toBeInTheDocument();
    const sent = requests.find(
      (r) => r.method === "POST" && r.path.endsWith("/messages"),
    );
    expect(sent).toMatchObject({
      csrf: CSRF_TOKEN,
      body: {
        content: "What is Net Revenue?",
        context: { type: "folder", id: "workspace", label: "Retail DW" },
      },
    });
  });

  it("flags a document whose passage looked like a prompt injection", async () => {
    const search = {
      name: "search_documents",
      arguments: { query: "refunds" },
      status: "ok",
      duration_ms: 12,
      result: null,
      flagged: ["refund-policy.md"],
    };
    renderApp(
      backend({
        answer: () =>
          sse([
            frame("started", { run_id: "r", message_id: "m" }),
            frame("tool", search),
            frame("text", { text: "Refunds take 14 days." }),
            frame("done", {
              run: run({ tool_calls: [search] }),
              message_id: "a",
            }),
          ]),
        detail: {
          conversation: NEW_CONVERSATION,
          messages: [
            {
              id: "m1",
              role: "user",
              content: "Refunds?",
              created_at: "2026-01-05T10:00:00Z",
              run: run({ tool_calls: [search] }),
              sender: ADA_SENDER,
              model: null,
              fell_back: false,
            },
            {
              id: "m2",
              role: "assistant",
              content: "Refunds take 14 days.",
              created_at: "2026-01-05T10:00:01Z",
              run: null,
              sender: null,
              model: null,
              fell_back: false,
            },
          ],
        },
      }),
      PATH,
    );
    await openAssistant();

    await ask("Refunds?");

    const note = await screen.findByText(/Possible prompt injection in/);
    expect(note).toHaveTextContent("refund-policy.md");
  });

  it("warns when the connection user of a source query can write", async () => {
    const query = {
      name: "run_source_query",
      arguments: { sql: "SELECT COUNT(*) FROM s.t" },
      status: "ok",
      duration_ms: 12,
      result: {
        columns: ["n"],
        row_count: 1,
        duration_ms: 12,
        can_write: true,
      },
    };
    renderApp(
      backend({
        answer: () =>
          sse([
            frame("started", { run_id: "r", message_id: "m" }),
            frame("tool", query),
            frame("text", { text: "Counted." }),
            frame("done", {
              run: run({ tool_calls: [query] }),
              message_id: "a",
            }),
          ]),
        detail: {
          conversation: NEW_CONVERSATION,
          messages: [
            {
              id: "m1",
              role: "user",
              content: "Count them",
              created_at: "2026-01-05T10:00:00Z",
              run: run({ tool_calls: [query] }),
              sender: ADA_SENDER,
              model: null,
              fell_back: false,
            },
            {
              id: "m2",
              role: "assistant",
              content: "Counted.",
              created_at: "2026-01-05T10:00:01Z",
              run: null,
              sender: null,
              model: null,
              fell_back: false,
            },
          ],
        },
      }),
      PATH,
    );
    await openAssistant();

    await ask("Count them");

    expect(await screen.findByText(/can change data/)).toBeInTheDocument();
  });

  it("shows each web search query as sent and each page read", async () => {
    const search = {
      name: "web_search",
      arguments: { query: "IFRS 9 stage 'Ahmed'" },
      status: "ok",
      duration_ms: 30,
      result: { query: "IFRS 9 stage", provider: "searxng", results: 3 },
    };
    const custom = {
      ...search,
      result: { query: "Risk", provider: "custom-ab012345", provider_label: "Team search", results: 1 },
    };
    const fetched = {
      name: "web_fetch",
      arguments: { url: "https://ifrs.example/9" },
      status: "ok",
      duration_ms: 40,
      result: { url: "https://ifrs.example/9", title: "IFRS 9", reader: "builtin", reader_label: "Built-in reader" },
    };
    const throughReader = {
      ...fetched,
      result: {...fetched.result,reader:"custom-12345678",reader_label:"Team reader"},
    };
    const throughJina = {
      name: "web_fetch",
      arguments: { url: "https://guarded.example/report" },
      status: "ok",
      duration_ms: 50,
      result: { url: "https://guarded.example/report", title: "Report", reader: "jina" },
    };
    const throughCrawl4ai = {
      name: "web_fetch",
      arguments: { url: "https://browser.example/page" },
      status: "ok",
      duration_ms: 60,
      result: { url: "https://browser.example/page", title: "Page", reader: "crawl4ai" },
    };
    renderApp(
      backend({
        answer: () =>
          sse([
            frame("started", { run_id: "r", message_id: "m" }),
            frame("tool", search),
            frame("tool", custom),
            frame("tool", fetched),
            frame("tool", throughReader),
            frame("tool", throughJina),
            frame("tool", throughCrawl4ai),
            frame("text", { text: "Three stages." }),
            frame("done", {
              run: run({ tool_calls: [search, custom, fetched, throughReader, throughJina, throughCrawl4ai] }),
              message_id: "a",
            }),
          ]),
        detail: {
          conversation: NEW_CONVERSATION,
          messages: [
            {
              id: "m1",
              role: "user",
              content: "IFRS 9 stages?",
              created_at: "2026-01-05T10:00:00Z",
              run: run({ tool_calls: [search, custom, fetched, throughReader, throughJina, throughCrawl4ai] }),
              sender: ADA_SENDER,
              model: null,
              fell_back: false,
            },
            {
              id: "m2",
              role: "assistant",
              content: "Three stages.",
              created_at: "2026-01-05T10:00:01Z",
              run: null,
              sender: null,
              model: null,
              fell_back: false,
            },
          ],
        },
      }),
      PATH,
    );
    await openAssistant();

    await ask("IFRS 9 stages?");

    const summary = await screen.findByText(
      "Searched the web 2 times · read 4 pages",
    );
    fireEvent.click(summary);
    const web = await screen.findByRole("list", { name: "Web access" });
    expect(web).toHaveTextContent("Searched the web (SearXNG): IFRS 9 stage");
    expect(web).toHaveTextContent("Searched the web (Team search): Risk");
    expect(web).not.toHaveTextContent("Ahmed");
    expect(web).toHaveTextContent("Read a web page: https://ifrs.example/9");
    expect(web).toHaveTextContent("Read a web page (Team reader): https://ifrs.example/9");
    expect(web).toHaveTextContent(
      "Read a web page (Jina): https://guarded.example/report",
    );
    expect(web).toHaveTextContent(
      "Read a web page (Crawl4AI): https://browser.example/page",
    );
  });

  it("shows the progress of a job the assistant started", async () => {
    const start = {
      name: "start_job",
      arguments: { title: "Explore tables", task: "x" },
      status: "ok",
      duration_ms: 5,
      result: { job_id: JOB_ID, title: "Explore tables" },
    };
    renderApp(
      backend({
        job: {
          id: JOB_ID,
          status: "running",
          progress: 40,
          error: null,
          log: "",
          plan: [
            { id: 1, text: "Read the tables", status: "done" },
            { id: 2, text: "Draft the mappings", status: "in_progress" },
            { id: 3, text: "Retry the profile", status: "failed" },
          ],
        },
        detail: {
          conversation: NEW_CONVERSATION,
          messages: [
            {
              id: "m1",
              role: "user",
              content: "Explore everything",
              created_at: "2026-01-05T10:00:00Z",
              run: run({ tool_calls: [start] }),
              sender: ADA_SENDER,
              model: null,
              fell_back: false,
            },
          ],
        },
        answer: () =>
          sse([
            frame("started", { run_id: "r", message_id: "m" }),
            frame("tool", start),
            frame("text", { text: "Started." }),
            frame("done", {
              run: run({ tool_calls: [start] }),
              message_id: "a",
            }),
          ]),
      }),
      PATH,
    );
    await openAssistant();

    await ask("Explore everything");

    const job = await screen.findByRole("status", {
      name: "Job: Explore tables",
    });
    expect(await within(job).findByText("running")).toBeInTheDocument();
    expect(within(job).getByRole("progressbar")).toHaveAttribute("value", "40");
    expect(
      within(job).getByRole("button", { name: "Cancel job" }),
    ).toBeInTheDocument();
    const plan = within(job).getByRole("list", { name: "Job plan" });
    const steps = within(plan).getAllByRole("listitem");
    expect(steps).toHaveLength(3);
    expect(steps[0]).toHaveTextContent("Read the tables");
    expect(steps[0]).toHaveTextContent("done");
    expect(steps[1]).toHaveTextContent("in progress");
    expect(steps[2]).toHaveTextContent("failed");
  });

  it("shows one live step line that each new step replaces, and drops it once the answer comes", async () => {
    const search = {
      name: "web_search",
      arguments: { query: "Passat trims" },
      status: "ok",
      duration_ms: 30,
      result: { query: "Passat trims", provider: "searxng", results: 3 },
    };
    const live = pushed();
    renderApp(backend({ answer: live.response }), PATH);
    await openAssistant();

    await ask("Passat trims?");

    expect(await screen.findByText("Thinking…")).toBeInTheDocument();
    live.push(frame("step", { name: "web_search", arguments: { query: "Passat trims" } }));
    expect(await screen.findByText("Searching the web…")).toBeInTheDocument();
    expect(screen.getByText("Passat trims")).toBeInTheDocument();
    expect(screen.queryByText("Thinking…")).not.toBeInTheDocument();

    live.push(frame("tool", search));
    live.push(frame("step", { name: "web_fetch", arguments: { url: "https://cars.example/passat" } }));
    expect(await screen.findByText("Reading a web page…")).toBeInTheDocument();
    expect(screen.getByText("https://cars.example/passat")).toBeInTheDocument();
    expect(screen.queryByText("Searching the web…")).not.toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Web access" })).toBeNull();

    live.push(frame("step", { name: "run_source_query", arguments: { sql: "SELECT 1\nFROM t" } }));
    expect(await screen.findByText("Running a source query…")).toBeInTheDocument();
    expect(screen.getByText("SELECT 1")).toBeInTheDocument();
    live.push(frame("step", { name: "some_new_tool", arguments: {} }));
    expect(await screen.findByText("Working…")).toBeInTheDocument();

    live.push(frame("text", { text: "Four trims." }));
    expect(await screen.findByText("Four trims.")).toBeInTheDocument();
    expect(screen.queryByText("Working…")).not.toBeInTheDocument();
    live.finish(run({ status: "completed" }));
  });

  it("shows the model's reasoning under the current step only", async () => {
    const live = pushed();
    renderApp(backend({ answer: live.response }), PATH);
    await openAssistant();

    await ask("Refunds?");
    live.push(frame("reasoning", { text: "Weighing the refund rules" }));

    expect(await screen.findByText("Weighing the refund rules")).toBeVisible();
    expect(screen.getByLabelText("Reasoning")).toBeInTheDocument();
    expect(screen.getByText("Thinking…")).toBeInTheDocument();
    live.push(frame("step", { name: "search_documents", arguments: { query: "refunds" } }));
    expect(await screen.findByText("Searching documents…")).toBeInTheDocument();
    expect(screen.queryByText("Weighing the refund rules")).not.toBeInTheDocument();
    live.finish(run({ status: "completed" }));
  });

  it("lets the member answer the question a paused job asked", async () => {
    const start = {
      name: "start_job",
      arguments: { title: "Explore tables", task: "x" },
      status: "ok",
      duration_ms: 5,
      result: { job_id: JOB_ID, title: "Explore tables" },
    };
    const paused = {
      id: JOB_ID,
      status: "paused",
      progress: 40,
      error: null,
      log: "",
      question: "Which KPIs matter?",
    };
    const answered = vi.fn((body: unknown) =>
      json({
        ...paused,
        status: "queued",
        question: null,
        ...(body as object),
      }),
    );
    renderApp(
      backend({
        job: paused,
        answered,
        detail: {
          conversation: NEW_CONVERSATION,
          messages: [
            {
              id: "m1",
              role: "user",
              content: "Explore everything",
              created_at: "2026-01-05T10:00:00Z",
              run: run({ tool_calls: [start] }),
              sender: ADA_SENDER,
              model: null,
              fell_back: false,
            },
          ],
        },
        answer: () =>
          sse([
            frame("started", { run_id: "r", message_id: "m" }),
            frame("tool", start),
            frame("done", {
              run: run({ tool_calls: [start] }),
              message_id: "a",
            }),
          ]),
      }),
      PATH,
    );
    await openAssistant();
    await ask("Explore everything");

    const job = await screen.findByRole("status", {
      name: "Job: Explore tables",
    });
    expect(await within(job).findByText("Which KPIs matter?")).toBeVisible();
    expect(
      within(job).getByRole("button", { name: "Cancel job" }),
    ).toBeInTheDocument();
    const send = within(job).getByRole("button", { name: "Send answer" });
    expect(send).toBeDisabled();

    fireEvent.change(within(job).getByLabelText("Your answer"), {
      target: { value: "The revenue ones." },
    });
    fireEvent.click(send);

    await waitFor(() =>
      expect(answered).toHaveBeenCalledWith({ answer: "The revenue ones." }),
    );
  });

  it("lets the member approve an action a paused job asks about", async () => {
    const start = {
      name: "start_job",
      arguments: { title: "Explore tables", task: "x" },
      status: "ok",
      duration_ms: 5,
      result: { job_id: JOB_ID, title: "Explore tables" },
    };
    const paused = {
      id: JOB_ID,
      status: "paused",
      progress: 40,
      error: null,
      log: "",
      question: "May I re-index every document of this Workspace?",
    };
    const answered = vi.fn((body: unknown) =>
      json({
        ...paused,
        status: "queued",
        question: null,
        ...(body as object),
      }),
    );
    renderApp(
      backend({
        job: paused,
        answered,
        detail: {
          conversation: NEW_CONVERSATION,
          messages: [
            {
              id: "m1",
              role: "user",
              content: "Explore everything",
              created_at: "2026-01-05T10:00:00Z",
              run: run({ tool_calls: [start] }),
              sender: ADA_SENDER,
              model: null,
              fell_back: false,
            },
          ],
        },
        answer: () =>
          sse([
            frame("started", { run_id: "r", message_id: "m" }),
            frame("tool", start),
            frame("done", {
              run: run({ tool_calls: [start] }),
              message_id: "a",
            }),
          ]),
      }),
      PATH,
    );
    await openAssistant();
    await ask("Explore everything");

    const job = await screen.findByRole("status", {
      name: "Job: Explore tables",
    });
    expect(
      await within(job).findByText(
        "May I re-index every document of this Workspace?",
      ),
    ).toBeVisible();
    expect(
      within(job).getByRole("button", { name: "Cancel job" }),
    ).toBeInTheDocument();
    fireEvent.click(within(job).getByRole("button", { name: "Approve" }));

    await waitFor(() =>
      expect(answered).toHaveBeenCalledWith({ answer: "Yes" }),
    );
    expect(
      within(job).getByRole("button", { name: "Decline" }),
    ).toBeInTheDocument();
  });

  it("stops the running answer with the Stop button", async () => {
    let finish: () => void = () => {};
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        const encoder = new TextEncoder();
        controller.enqueue(encoder.encode(frame("text", { text: "Looking" })));
        finish = () => {
          controller.enqueue(
            encoder.encode(
              frame("done", {
                run: run({ status: "cancelled" }),
                message_id: null,
              }),
            ),
          );
          controller.close();
        };
      },
    });
    const requests = renderApp(
      backend({
        answer: () =>
          new Response(stream, {
            headers: { "Content-Type": "text/event-stream" },
          }),
        stopped: () => finish(),
      }),
      PATH,
    );
    await openAssistant();

    await ask("Dig into it");
    expect(await screen.findByText("Looking")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));

    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: "Stop" }),
      ).not.toBeInTheDocument(),
    );
    expect(
      requests.find(
        (r) =>
          r.method === "POST" &&
          r.path === `${ASSISTANT}/${CONVERSATION_ID}/stop`,
      ),
    ).toMatchObject({ csrf: CSRF_TOKEN });
  });

  it("shows why the assistant could not answer, with a Retry beside the question", async () => {
    const failed = run({
      status: "failed",
      error_code: "token_budget_exhausted",
      error_message: "The Workspace's monthly AI token budget is used up.",
    });
    let asked = false;
    const requests = renderApp(
      backend({
        sent: () => {
          asked = true;
          return json({ run_id: RUN_ID, message_id: "m1" }, 202);
        },
        detail: () =>
          asked ? conversationWith(question("Hello?", failed)) : conversationWith(),
        answer: () =>
          sse([
            frame("started", { run_id: RUN_ID, message_id: "m1" }),
            frame("done", { run: failed, message_id: null }),
          ]),
        retried: () => json({ run_id: RUN_ID, message_id: "m1" }, 202),
      }),
      PATH,
    );
    await openAssistant();

    await ask("Hello?");

    const conversation = screen.getByRole("list", { name: "Conversation" });
    const alert = await within(conversation).findByRole("alert");
    expect(alert).toHaveTextContent("The assistant could not answer");
    expect(alert).toHaveTextContent("monthly AI token budget is used up");
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() =>
      expect(
        requests.some((r) => r.method === "POST" && r.path.endsWith("/retry")),
      ).toBe(true),
    );
  });

  it("offers Retry only beside the last message, when its answer failed or was interrupted", async () => {
    renderApp(
      backend({
        conversations: [NEW_CONVERSATION],
        detail: conversationWith(
          question("First", run({ status: "failed" }), "q1"),
          question(
            "Second",
            run({
              status: "failed",
              error_code: "interrupted",
              error_message: "The answer was interrupted; ask again.",
            }),
            "q2",
          ),
        ),
      }),
      PATH,
    );
    await openAssistant();

    expect(
      await screen.findByText(/The answer was interrupted; ask again\./),
    ).toBeInTheDocument();
    const [retry] = screen.getAllByRole("button", { name: "Retry" });
    expect(screen.getAllByRole("button", { name: "Retry" })).toHaveLength(1);
    expect(retry?.closest("li")).toHaveTextContent("Second");
  });

  it.each([
    ["stopped", run({ status: "cancelled" })],
    ["finished", run()],
  ])("offers no Retry once an answer was %s", async (_, ended) => {
    renderApp(
      backend({
        conversations: [NEW_CONVERSATION],
        detail: conversationWith(question("Asked", ended)),
      }),
      PATH,
    );
    await openAssistant();

    expect(await screen.findByText("Asked")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });

  it("is read-only in an archived Workspace", async () => {
    renderApp(
      backend({
        status: "archived",
        conversations: [NEW_CONVERSATION],
        detail: {
          conversation: NEW_CONVERSATION,
          messages: [
            {
              id: "m1",
              role: "user",
              content: "An old question",
              created_at: "2026-01-05T10:00:00Z",
              run: run(),
              sender: ADA_SENDER,
              model: null,
              fell_back: false,
            },
          ],
        },
      }),
      PATH,
    );
    await openAssistant();

    expect(await screen.findByText("An old question")).toBeInTheDocument();
    expect(screen.getByText(/conversations are read-only/)).toBeInTheDocument();
    expect(
      screen.queryByLabelText("Ask the assistant"),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "New conversation" }),
    ).not.toBeInTheDocument();
  });

  it("shows a Viewer a colleague's shared conversation with the input disabled and no toggle", async () => {
    const shared = {
      ...NEW_CONVERSATION,
      mine: false,
      can_post: false,
      shared_with_workspace: true,
    };
    renderApp(
      backend({
        conversations: [shared],
        detail: { conversation: shared, messages: [] },
      }),
      PATH,
    );
    await openAssistant();

    expect(
      await screen.findByText(/Viewers can only read/),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Ask the assistant")).toBeDisabled();
    expect(
      screen.queryByLabelText(/Share with the Workspace/),
    ).not.toBeInTheDocument();
  });

  it("lets an Editor post in a colleague's shared conversation but not share it", async () => {
    const shared = {
      ...NEW_CONVERSATION,
      mine: false,
      can_post: true,
      shared_with_workspace: true,
    };
    renderApp(
      backend({
        conversations: [shared],
        detail: { conversation: shared, messages: [] },
      }),
      PATH,
    );
    await openAssistant();

    expect(
      (await screen.findAllByText("New conversation")).length,
    ).toBeGreaterThan(0);
    expect(screen.getByLabelText("Ask the assistant")).toBeEnabled();
    expect(
      screen.queryByLabelText(/Share with the Workspace/),
    ).not.toBeInTheDocument();
  });

  it("lets the starter share a conversation", async () => {
    const requests = renderApp(
      backend({ conversations: [NEW_CONVERSATION] }),
      PATH,
    );
    await openAssistant();

    fireEvent.click(
      await screen.findByRole("button", { name: /^Sharing/ }),
    );
    fireEvent.click(
      await screen.findByRole("switch", { name: /Share with the Workspace/ }),
    );

    await waitFor(() =>
      expect(requests.find((r) => r.method === "PATCH")).toMatchObject({
        path: `${ASSISTANT}/${CONVERSATION_ID}`,
        body: { shared_with_workspace: true },
        csrf: CSRF_TOKEN,
      }),
    );
  });
});

describe("feedback on answers", () => {
  function answered(feedback: Run["feedback"] = null): ConversationDetail {
    return {
      conversation: NEW_CONVERSATION,
      messages: [
        {
          id: "m1",
          role: "user",
          content: "What is Net Revenue?",
          created_at: "2026-01-05T10:00:00Z",
          run: run({ id: RUN_ID, feedback }),
          sender: ADA_SENDER,
          model: null,
          fell_back: false,
        },
        {
          id: "m2",
          role: "assistant",
          content: "A KPI.",
          created_at: "2026-01-05T10:00:05Z",
          run: null,
          sender: null,
          model: null,
          fell_back: false,
        },
      ],
    };
  }

  it("rates an answer, then adds a comment to the same rating", async () => {
    const rated = vi.fn((body: unknown) =>
      json({ ...(body as object), updated_at: "2026-01-05T10:01:00Z" }),
    );
    const requests = renderApp(
      backend({
        conversations: [NEW_CONVERSATION],
        detail: answered(),
        rated,
      }),
      PATH,
    );
    await openAssistant();

    fireEvent.click(await screen.findByRole("button", { name: "Bad answer" }));
    await waitFor(() =>
      expect(rated).toHaveBeenCalledWith({ rating: "down", comment: null }),
    );
    expect(requests.find((r) => r.method === "PUT")?.csrf).toBe(CSRF_TOKEN);
  });

  it("shows the saved rating and lets the member change it and its comment", async () => {
    const rated = vi.fn((body: unknown) =>
      json({ ...(body as object), updated_at: "2026-01-05T10:02:00Z" }),
    );
    renderApp(
      backend({
        conversations: [NEW_CONVERSATION],
        detail: answered({
          rating: "down",
          comment: "Too vague",
          updated_at: "2026-01-05T10:01:00Z",
        }),
        rated,
      }),
      PATH,
    );
    await openAssistant();

    expect(
      await screen.findByRole("button", { name: "Bad answer" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Good answer" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );

    fireEvent.click(screen.getByRole("button", { name: "Good answer" }));
    await waitFor(() =>
      expect(rated).toHaveBeenLastCalledWith({
        rating: "up",
        comment: "Too vague",
      }),
    );

    fireEvent.click(screen.getByRole("button", { name: "Edit comment" }));
    fireEvent.change(screen.getByLabelText("Comment on this answer"), {
      target: { value: "Clear now" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save comment" }));
    await waitFor(() =>
      expect(rated).toHaveBeenLastCalledWith({
        rating: "down",
        comment: "Clear now",
      }),
    );
  });

  it("does not offer ratings in an archived Workspace", async () => {
    renderApp(
      backend({
        status: "archived",
        conversations: [NEW_CONVERSATION],
        detail: answered(),
      }),
      PATH,
    );
    await openAssistant();

    await screen.findByText("A KPI.");
    expect(
      screen.queryByRole("button", { name: "Good answer" }),
    ).not.toBeInTheDocument();
  });
});

describe("the chat's messages, input and Conversation list", () => {
  afterEach(() => vi.useRealTimers());

  it("shows each message's sender with an initials avatar and its time", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-01-05T10:02:00Z"));
    renderApp(
      backend({
        conversations: [{ ...NEW_CONVERSATION, mine: false }],
        detail: {
          conversation: { ...NEW_CONVERSATION, mine: false },
          messages: [
            {
              id: "m1",
              role: "user",
              content: "Which tables hold loans?",
              created_at: "2026-01-05T10:00:00Z",
              run: run(),
              sender: { id: "g", email: "grace.hopper@example.com" },
              model: null,
              fell_back: false,
            },
            {
              id: "m2",
              role: "assistant",
              content: "The loan tables.",
              created_at: "2026-01-05T10:01:30Z",
              run: null,
              sender: null,
              model: null,
              fell_back: false,
            },
          ],
        },
      }),
      PATH,
    );
    await openAssistant();

    const question = await screen.findByRole("listitem", {
      name: /grace\.hopper@example\.com/,
    });
    expect(
      within(question).getByText("grace.hopper@example.com"),
    ).toBeInTheDocument();
    expect(within(question).getByText("GH")).toBeInTheDocument();
    const time = within(question).getByText("2 min ago");
    expect(time).toHaveAttribute("dateTime", "2026-01-05T10:00:00Z");
    expect(time).toHaveAttribute(
      "title",
      new Date("2026-01-05T10:00:00Z").toLocaleString(),
    );
    const reply = screen.getByRole("listitem", { name: /DAWAM/ });
    expect(within(reply).getByText("just now")).toBeInTheDocument();
  });

  it("sends with Enter and adds a line with Shift+Enter", async () => {
    const requests = renderApp(
      backend({
        answer: () =>
          sse([
            frame("started", { run_id: "r", message_id: "m" }),
            frame("done", { run: run(), message_id: "a" }),
          ]),
      }),
      PATH,
    );
    await openAssistant();
    const input = await screen.findByLabelText("Ask the assistant");
    fireEvent.change(input, { target: { value: "Line one" } });

    fireEvent.keyDown(input, { key: "Enter", shiftKey: true });
    expect(requests.some((r) => r.path.endsWith("/messages"))).toBe(false);

    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() =>
      expect(
        requests.find(
          (r) => r.method === "POST" && r.path.endsWith("/messages"),
        ),
      ).toMatchObject({ body: { content: "Line one" } }),
    );
  });

  it("lists the conversations in a sidebar that opens, switches and collapses", async () => {
    const OTHER = "88888888-8888-4888-8888-888888888888";
    const requests = renderApp(
      backend({
        conversations: [
          { ...NEW_CONVERSATION, title: "Revenue questions" },
          { ...NEW_CONVERSATION, id: OTHER, title: "Loan tables", mine: false },
        ],
      }),
      PATH,
    );
    await openAssistant();

    const toggle = await screen.findByRole("button", {
      name: "Show conversations",
    });
    expect(
      screen.queryByRole("navigation", { name: "Conversations" }),
    ).toBeNull();
    fireEvent.click(toggle);
    const list = screen.getByRole("navigation", { name: "Conversations" });
    expect(
      within(list).getByRole("button", { name: "New conversation" }),
    ).toBeInTheDocument();
    expect(
      await within(list).findByRole("button", { name: /^Revenue questions/ }),
    ).toHaveAttribute("aria-current", "true");

    fireEvent.click(within(list).getByRole("button", { name: /^Loan tables/ }));
    await waitFor(() =>
      expect(requests.some((r) => r.path === `${ASSISTANT}/${OTHER}`)).toBe(
        true,
      ),
    );
    // On a narrow screen (jsdom matches no media query) the list is a drawer: picking closes it.
    expect(
      screen.queryByRole("navigation", { name: "Conversations" }),
    ).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Show conversations" }));
    expect(
      screen.getByRole("navigation", { name: "Conversations" }),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Hide conversations" }));
    expect(
      screen.queryByRole("navigation", { name: "Conversations" }),
    ).toBeNull();
  });
});

describe("deleting a conversation", () => {
  it("offers Delete only on the member's own conversations, asks first and removes it", async () => {
    const OTHER = "88888888-8888-4888-8888-888888888888";
    const requests = renderApp(
      backend({
        conversations: [
          { ...NEW_CONVERSATION, title: "Revenue questions" },
          {
            ...NEW_CONVERSATION,
            id: OTHER,
            title: "Loan tables",
            shared_with_workspace: true,
            mine: false,
            can_post: false,
          },
        ],
      }),
      PATH,
    );
    await openAssistant();
    fireEvent.click(
      await screen.findByRole("button", { name: "Show conversations" }),
    );
    const list = screen.getByRole("navigation", { name: "Conversations" });
    await within(list).findByRole("button", { name: /^Loan tables/ });

    expect(
      within(list).queryByRole("button", { name: "Delete Loan tables" }),
    ).toBeNull();
    fireEvent.click(
      within(list).getByRole("button", { name: "Delete Revenue questions" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Delete conversation",
    });
    fireEvent.click(
      within(dialog).getByRole("button", { name: "Delete conversation" }),
    );

    await waitFor(() =>
      expect(
        requests.some(
          (r) =>
            r.method === "DELETE" &&
            r.path === `${ASSISTANT}/${CONVERSATION_ID}`,
        ),
      ).toBe(true),
    );
    await waitFor(() =>
      expect(
        within(list).queryByRole("button", { name: /^Revenue questions/ }),
      ).toBeNull(),
    );
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

describe("answers that run in the background", () => {
  const OTHER = "88888888-8888-4888-8888-888888888888";

  it("reattaches to a running answer when its conversation opens, and Stop still works", async () => {
    const live = pushed();
    const requests = renderApp(
      backend({
        conversations: [{ ...NEW_CONVERSATION, activity: "answering" }],
        detail: conversationWith(question("Still going?", run({ status: "running" }))),
        answer: live.response,
        stopped: () => live.finish(run({ status: "cancelled" })),
      }),
      PATH,
    );
    await openAssistant();
    live.push(frame("started", { run_id: RUN_ID, message_id: "m1" }));
    live.push(frame("text", { text: "So far " }));

    expect(await screen.findByText(/So far/)).toBeInTheDocument();
    live.push(frame("text", { text: "and more." }));
    expect(await screen.findByText("So far and more.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Send" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    await waitFor(() =>
      expect(
        requests.some((r) => r.method === "POST" && r.path.endsWith("/stop")),
      ).toBe(true),
    );
  });

  it("follows the answer again when its stream drops before the answer is done", async () => {
    const so_far = [
      frame("started", { run_id: RUN_ID, message_id: "m" }),
      frame("text", { text: "Half" }),
    ];
    const again = pushed();
    let opened = 0;
    const requests = renderApp(
      backend({
        answer: () => {
          opened += 1;
          return opened === 1 ? sse(so_far) : again.response(); // the first drops: no `done`
        },
      }),
      PATH,
    );
    await openAssistant();

    await ask("Long one?");
    await waitFor(() =>
      expect(requests.filter((r) => r.path.endsWith("/stream"))).toHaveLength(2),
    );
    again.push(so_far.join("")); // the stream replays the answer from its start
    again.push(frame("text", { text: " and the rest." }));

    const reply = within(screen.getByRole("list", { name: "Conversation" })).getByRole(
      "listitem",
      { name: /DAWAM/ },
    );
    await waitFor(() => expect(reply).toHaveTextContent("Half and the rest."));
    expect(reply).not.toHaveTextContent("HalfHalf");
    again.finish(run());
  });

  it("waits longer after each drop with no event, then stops following and shows what was saved", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let opened = 0;
      const requests = renderApp(
        backend({
          answer: () => {
            opened += 1;
            return opened === 1
              ? sse([frame("started", { run_id: RUN_ID, message_id: "m" })])
              : sse([]); // the connection drops before any event
          },
        }),
        PATH,
      );
      await openAssistant();
      const streams = () => requests.filter((r) => r.path.endsWith("/stream")).length;

      await ask("Long one?");
      await waitFor(() => expect(streams()).toBe(1));
      // The first connection brought an event, so the drops after it count from one.
      for (const [wait, total] of [
        [1000, 2],
        [2000, 3],
        [4000, 4],
        [8000, 5],
      ] as const) {
        expect(streams()).toBe(total - 1);
        await vi.advanceTimersByTimeAsync(wait - 50);
        expect(streams()).toBe(total - 1);
        await vi.advanceTimersByTimeAsync(100);
        await waitFor(() => expect(streams()).toBe(total));
      }
      await vi.advanceTimersByTimeAsync(30000);

      expect(streams()).toBe(5);
      expect(await screen.findByRole("button", { name: "Send" })).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps New, switching, search results and Delete on while an answer runs", async () => {
    const live = pushed();
    const requests = renderApp(
      backend({
        conversations: [
          { ...NEW_CONVERSATION, title: "Revenue questions" },
          { ...NEW_CONVERSATION, id: OTHER, title: "Loan tables" },
        ],
        hits: [
          {
            kind: "conversation",
            conversation_id: OTHER,
            conversation_title: "Loan tables",
            shared_with_workspace: false,
            mine: true,
            message_id: null,
            snippet: "Loan tables",
            at: "2026-01-05T10:00:00Z",
          },
        ],
        answer: live.response,
      }),
      PATH,
    );
    await openAssistant();
    await ask("A long one");
    expect(await screen.findByRole("button", { name: "Stop" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Show conversations" }));
    const list = screen.getByRole("navigation", { name: "Conversations" });
    expect(within(list).getByRole("button", { name: "New conversation" })).toBeEnabled();
    expect(within(list).getByRole("button", { name: /^Loan tables/ })).toBeEnabled();
    expect(
      within(list).getByRole("button", { name: "Delete Revenue questions" }),
    ).toBeEnabled();
    expect(
      within(list).getByRole("button", { name: /^Revenue questions/ }),
    ).toHaveTextContent("answering…");

    fireEvent.change(within(list).getByRole("searchbox"), {
      target: { value: "loan" },
    });
    const hit = await within(
      await screen.findByRole("list", { name: "Search results" }),
    ).findByRole("button", { name: /Loan tables/ });
    expect(hit).toBeEnabled();
    fireEvent.click(hit);

    await waitFor(() =>
      expect(requests.some((r) => r.path === `${ASSISTANT}/${OTHER}`)).toBe(true),
    );
    live.finish(run());
  });

  it("marks an answering conversation and one whose job waits for a reply", async () => {
    renderApp(
      backend({
        conversations: [
          { ...NEW_CONVERSATION, title: "Revenue questions", activity: "answering" },
          { ...NEW_CONVERSATION, id: OTHER, title: "Loan tables", activity: "needs_reply" },
          {
            ...NEW_CONVERSATION,
            id: "99999999-0000-4999-8999-999999999999",
            title: "Quiet one",
            activity: null,
          },
        ],
      }),
      PATH,
    );
    await openAssistant();
    fireEvent.click(await screen.findByRole("button", { name: "Show conversations" }));
    const list = screen.getByRole("navigation", { name: "Conversations" });

    expect(
      await within(list).findByRole("button", { name: /^Revenue questions/ }),
    ).toHaveTextContent("answering…");
    expect(within(list).getByRole("button", { name: /^Loan tables/ })).toHaveTextContent(
      "needs your reply",
    );
    const quiet = within(list).getByRole("button", { name: /^Quiet one/ });
    expect(quiet).not.toHaveTextContent("answering…");
    expect(quiet).not.toHaveTextContent("needs your reply");
  });

  it.each([
    ["answering", true],
    [null, false],
  ] as const)(
    "adds the still-answering note to the delete dialog (activity %s)",
    async (activity, noted) => {
      renderApp(
        backend({
          conversations: [{ ...NEW_CONVERSATION, title: "Revenue questions", activity }],
          detail: conversationWith(
            question("Hi", run({ status: activity ? "running" : "completed" })),
          ),
          answer: activity ? pushed().response : undefined,
        }),
        PATH,
      );
      await openAssistant();
      fireEvent.click(await screen.findByRole("button", { name: "Show conversations" }));
      fireEvent.click(
        await screen.findByRole("button", { name: "Delete Revenue questions" }),
      );

      const dialog = await screen.findByRole("dialog", { name: "Delete conversation" });
      if (noted) {
        expect(dialog).toHaveTextContent("It's still answering; deleting stops it.");
      } else {
        expect(dialog).not.toHaveTextContent("still answering");
      }
    },
  );
});

describe("the Conversation drawer on a narrow screen", () => {
  it("takes focus on open, and Escape closes only the drawer", async () => {
    renderApp(
      backend({
        conversations: [{ ...NEW_CONVERSATION, title: "Revenue questions" }],
      }),
      PATH,
    );
    await openAssistant();

    const toggle = await screen.findByRole("button", {
      name: "Show conversations",
    });
    fireEvent.click(toggle);
    const list = screen.getByRole("navigation", { name: "Conversations" });
    await waitFor(() =>
      expect(
        within(list).getByRole("button", { name: "New conversation" }),
      ).toHaveFocus(),
    );

    fireEvent.keyDown(document.activeElement as HTMLElement, { key: "Escape" });

    expect(
      screen.queryByRole("navigation", { name: "Conversations" }),
    ).toBeNull();
    expect(screen.getByLabelText("Ask the assistant")).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Show conversations" }),
    ).toHaveFocus();
  });
});

describe("splitFrames", () => {
  it("keeps an unfinished frame for the next chunk", () => {
    const first = splitFrames('event: text\ndata: {"text":"a"}\n\nevent: te');
    expect(first.frames).toEqual([{ event: "text", data: '{"text":"a"}' }]);
    expect(first.rest).toBe("event: te");
  });
});

describe("explaining and fixing a failed check", () => {
  const CHECK = {
    check_code: "fact_has_dimension_fk",
    title: "Fact has a dimension key",
    category: "structure",
    severity: "error",
    layer: "core",
    object_type: "table",
    object_id: "55555555-5555-4555-8555-555555555555",
    table_id: "55555555-5555-4555-8555-555555555555",
    object_name: "fact_loan",
    message: "No dimension key.",
    fix_hint: "Add one.",
    link: "/",
  };

  function withChecks(permissions: string[], checks: object[] = [CHECK]) {
    const base = backend({
      answer: () =>
        sse([
          frame("started", { run_id: "r", message_id: "m" }),
          frame("done", { run: run(), message_id: "a" }),
        ]),
    });
    return (r: ApiRequest) => {
      if (r.method === "GET" && r.path === API) {
        return json({ ...workspace(), permissions });
      }
      if (r.method === "GET" && r.path === `${API}/data-warehouse`) {
        return json({ set_up: true, version: 1 });
      }
      if (r.method === "GET" && r.path === `${API}/systems`) {
        return json({ items: [], next_cursor: null });
      }
      if (r.path === `${API}/data-warehouse/score`) {
        return json({
          score: 80,
          grade: "B",
          capped: false,
          calculated_at: "2026-12-03T10:14:00Z",
          layers: [
            { layer: "core", score: 85, grade: "B", scored: true, table_count: 3 },
          ],
          tables: [],
          failed_checks: checks,
          checks_passed: 0,
          checks_failed: checks.length,
          disabled_checks: [],
          last_failure_at: null,
        });
      }
      return base(r);
    };
  }

  it("lets a viewer explain, asking for the steps to fix, sending the check as context", async () => {
    const requests = renderApp(
      withChecks(["assistant.ask", "workspace.view"]),
      `${PATH}?folder=dw/core/checks`,
    );
    await openAssistant();

    fireEvent.click(await screen.findByRole("button", { name: "Explain" }));

    await waitFor(() =>
      expect(
        requests.some(
          (r) => r.method === "POST" && r.path.endsWith("/messages"),
        ),
      ).toBe(true),
    );
    const sent = requests.find(
      (r) => r.method === "POST" && r.path.endsWith("/messages"),
    );
    expect(sent).toMatchObject({
      body: {
        content: expect.stringMatching(/fact_loan.*steps to fix/),
        context: { type: "failed_check", id: CHECK.object_id },
      },
    });
  });
});

describe("explaining an AI review finding", () => {
  const REVIEW_ID = "r1000000-0000-4000-8000-000000000001";
  const FINDING = {
    title: "Grain mixes returns",
    detail: "Order lines and returns share the fact.",
    category: "Ambiguous grain",
    severity: "high",
    area: "core",
    table_id: null,
    table: null,
    suggestion: "Split returns out.",
  };

  it("asks how to fix it, sending the finding as context", async () => {
    const base = backend({
      answer: () =>
        sse([
          frame("started", { run_id: "r", message_id: "m" }),
          frame("done", { run: run(), message_id: "a" }),
        ]),
    });
    const requests = renderApp((r: ApiRequest) => {
      if (r.method === "GET" && r.path === API) {
        return json({ ...workspace(), permissions: ["assistant.ask", "workspace.view"] });
      }
      if (r.method === "GET" && r.path === `${API}/data-warehouse`) {
        return json({ set_up: true, version: 1 });
      }
      if (r.method === "GET" && r.path === `${API}/systems`) {
        return json({ items: [], next_cursor: null });
      }
      if (r.path === `${API}/data-warehouse/evaluations`) {
        return json({
          items: [
            {
              id: REVIEW_ID,
              area_scores: { core: { score: 64, reason: "Unclear grain." } },
              score: 64,
              grade: "D",
              findings: [FINDING],
              tables_read: 3,
              kpis_read: 0,
              truncated: false,
              created_by: null,
              created_at: "2026-12-10T14:32:00Z",
            },
          ],
          running_job_id: null,
          last_failure_at: null,
          last_failure_reason: null,
          has_agent_model: true,
        });
      }
      return base(r);
    }, `${PATH}?folder=dw/ai-review`);
    await openAssistant();

    fireEvent.click(await screen.findByRole("button", { name: "Explain" }));

    await waitFor(() =>
      expect(
        requests.some((r) => r.method === "POST" && r.path.endsWith("/messages")),
      ).toBe(true),
    );
    const sent = requests.find((r) => r.method === "POST" && r.path.endsWith("/messages"));
    expect(sent).toMatchObject({
      body: {
        content: "Explain this AI review finding and how to fix it: Grain mixes returns",
        context: { type: "ai_review_finding", id: `${REVIEW_ID}:0`, label: FINDING.title },
      },
    });
    expect(screen.getByText("Opened the Assistant with this finding")).toBeInTheDocument();
  });
});

const BIG = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const SMALL = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const AI = {
  agent_models: [
    {
      id: BIG,
      name: "Big",
      provider_name: "Cloud",
      internal: false,
      is_default: true,
      limited: false,
      reasoning: false,
    },
    {
      id: SMALL,
      name: "Small",
      provider_name: "Cloud",
      internal: false,
      is_default: false,
      limited: true,
      reasoning: true,
    },
  ],
};
const ANSWERED = sse([
  frame("started", { run_id: "r", message_id: "m" }),
  frame("text", { text: "Done." }),
  frame("done", { run: run(), message_id: "a", model: "Small" }),
]);

describe("picking the model of a message", () => {
  it("lists the allowed chat models, starts on the Workspace's agent model and sends the pick", async () => {
    const requests = renderApp(
      backend({ ai: AI, answer: () => ANSWERED.clone() }),
      PATH,
    );
    await openAssistant();

    const picker = await screen.findByRole("button", {
      name: "Model for this message: Big",
    });
    openMenu(picker);
    const options = await screen.findAllByRole("menuitemradio");
    expect(options.map((o) => o.textContent)).toEqual([
      "BigCloud",
      "SmallCloudlimited",
    ]);
    expect(options[0]).toBeChecked();
    fireEvent.click(options[1]!);
    await screen.findByRole("button", { name: "Model for this message: Small" });
    await ask("Hi");

    await waitFor(() =>
      expect(
        requests.find(
          (r) => r.method === "POST" && r.path.endsWith("/messages"),
        ),
      ).toMatchObject({ body: { content: "Hi", model_id: SMALL } }),
    );
  });

  it("starts on the Conversation's last pick and sends no model until another is picked", async () => {
    const conversation = { ...NEW_CONVERSATION, model_id: SMALL };
    const requests = renderApp(
      backend({
        ai: AI,
        conversations: [conversation],
        detail: { conversation, messages: [] },
        answer: () => ANSWERED.clone(),
      }),
      PATH,
    );
    await openAssistant();

    await screen.findByRole("button", { name: "Model for this message: Small" });
    await ask("Hi");

    await waitFor(() =>
      expect(
        requests.find(
          (r) => r.method === "POST" && r.path.endsWith("/messages"),
        )?.body,
      ).toMatchObject({ content: "Hi", model_id: null }),
    );
  });

  it("shows the effort picker only for a reasoning model, on Medium, and sends the pick", async () => {
    const requests = renderApp(
      backend({ ai: AI, answer: () => ANSWERED.clone() }),
      PATH,
    );
    await openAssistant();

    await screen.findByRole("button", { name: "Model for this message: Big" });
    expect(screen.queryByRole("button", { name: /^Effort for/ })).toBeNull();
    openMenu(screen.getByRole("button", { name: "Model for this message: Big" }));
    fireEvent.click((await screen.findAllByRole("menuitemradio"))[1]!);
    openMenu(
      await screen.findByRole("button", {
        name: "Effort for this message: Medium",
      }),
    );
    const options = await screen.findAllByRole("menuitemradio");
    expect(options.map((o) => o.textContent)).toEqual(["Low", "Medium", "High"]);
    fireEvent.click(options[2]!);
    await screen.findByRole("button", { name: "Effort for this message: High" });
    await ask("Hi");

    await waitFor(() =>
      expect(
        requests.find(
          (r) => r.method === "POST" && r.path.endsWith("/messages"),
        )?.body,
      ).toMatchObject({ content: "Hi", model_id: SMALL, effort: "high" }),
    );
  });

  it("starts the effort picker on the Conversation's saved effort", async () => {
    const conversation = { ...NEW_CONVERSATION, model_id: SMALL, effort: "low" as const };
    renderApp(
      backend({
        ai: AI,
        conversations: [conversation],
        detail: { conversation, messages: [] },
      }),
      PATH,
    );
    await openAssistant();

    await screen.findByRole("button", { name: "Effort for this message: Low" });
  });

  it("labels each reply with the model that answered", async () => {
    renderApp(
      backend({
        ai: AI,
        conversations: [NEW_CONVERSATION],
        detail: {
          conversation: NEW_CONVERSATION,
          messages: [
            {
              id: "m1",
              role: "user",
              content: "Hello",
              created_at: "2026-01-05T10:00:00Z",
              run: run(),
              sender: ADA_SENDER,
              model: null,
              fell_back: false,
            },
            {
              id: "m2",
              role: "assistant",
              content: "Hi there.",
              created_at: "2026-01-05T10:00:01Z",
              run: null,
              sender: null,
              model: "Small",
              fell_back: false,
            },
          ],
        },
      }),
      PATH,
    );
    await openAssistant();

    const reply = await screen.findByRole("listitem", { name: /DAWAM/ });
    expect(within(reply).getByLabelText("Answered by")).toHaveTextContent(
      "Small",
    );
  });

  it("names a fallback model that took over as such", async () => {
    renderApp(
      backend({
        ai: AI,
        conversations: [NEW_CONVERSATION],
        detail: {
          conversation: NEW_CONVERSATION,
          messages: [
            {
              id: "m1",
              role: "user",
              content: "Hello",
              created_at: "2026-01-05T10:00:00Z",
              run: run(),
              sender: ADA_SENDER,
              model: null,
              fell_back: false,
            },
            {
              id: "m2",
              role: "assistant",
              content: "Hi there.",
              created_at: "2026-01-05T10:00:01Z",
              run: null,
              sender: null,
              model: "openai/gpt-oss-120b",
              fell_back: true,
            },
          ],
        },
      }),
      PATH,
    );
    await openAssistant();

    const reply = await screen.findByRole("listitem", { name: /DAWAM/ });
    expect(within(reply).getByLabelText("Answered by")).toHaveTextContent(
      "openai/gpt-oss-120b (fallback)",
    );
  });

  it("keeps the picker when a light model's fallback answered", async () => {
    const light = sse([
      frame("started", { run_id: "r", message_id: "m" }),
      frame("text", { text: "Done." }),
      frame("done", {
        run: run(),
        message_id: "a",
        model: "spare-light",
        model_id: "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
        fell_back: true,
        pick_moved: false,
      }),
    ]);
    const requests = renderApp(
      backend({ ai: AI, answer: () => light.clone() }),
      PATH,
    );
    await openAssistant();
    await screen.findByRole("button", { name: "Model for this message: Big" });

    await ask("Hi");
    await ask("Again");

    await waitFor(() =>
      expect(
        requests.filter(
          (r) => r.method === "POST" && r.path.endsWith("/messages"),
        )[1]?.body,
      ).toMatchObject({ content: "Again", model_id: null }),
    );
    expect(
      screen.getByRole("button", { name: "Model for this message: Big" }),
    ).toBeInTheDocument();
  });

  it("switches the picker to the fallback that answered, and the member can switch back", async () => {
    const fellBack = sse([
      frame("started", { run_id: "r", message_id: "m" }),
      frame("text", { text: "Done." }),
      frame("done", {
        run: run(),
        message_id: "a",
        model: "Small",
        model_id: SMALL,
        fell_back: true,
        pick_moved: true,
      }),
    ]);
    const requests = renderApp(
      backend({ ai: AI, answer: () => fellBack.clone() }),
      PATH,
    );
    await openAssistant();
    await screen.findByRole("button", { name: "Model for this message: Big" });

    await ask("Hi");

    const picker = await screen.findByRole("button", {
      name: "Model for this message: Small",
    });
    openMenu(picker);
    fireEvent.click((await screen.findAllByRole("menuitemradio"))[0]!);
    await screen.findByRole("button", { name: "Model for this message: Big" });
    await ask("Again");

    await waitFor(() =>
      expect(
        requests.filter(
          (r) => r.method === "POST" && r.path.endsWith("/messages"),
        )[1]?.body,
      ).toMatchObject({ content: "Again", model_id: BIG }),
    );
  });

  it("searches past conversations and job summaries and opens a hit", async () => {
    const OTHER_ID = "55555555-5555-4555-8555-555555555555";
    const requests = renderApp(
      backend({
        conversations: [{ ...NEW_CONVERSATION, title: "Daily chat" }],
        hits: [
          {
            kind: "job_summary",
            conversation_id: OTHER_ID,
            conversation_title: "Lineage review",
            shared_with_workspace: true,
            mine: false,
            message_id: "m9",
            snippet: "Job finished: mapped dim_customer.churn_flag",
            at: "2026-01-06T10:00:00Z",
          },
        ],
      }),
      PATH,
    );
    await openAssistant();
    fireEvent.click(
      await screen.findByRole("button", { name: "Show conversations" }),
    );

    fireEvent.change(await screen.findByLabelText("Search conversations"), {
      target: { value: " churn_flag " },
    });

    const results = await screen.findByRole(
      "list",
      { name: "Search results" },
      { timeout: 3000 },
    );
    // The list shows at once, but the search runs only after the debounce: wait for its hit
    // before checking the request it sent.
    expect(
      await within(results).findByText("Lineage review", {}, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(
      requests.filter((r) => r.path === `${ASSISTANT}/search`).at(-1)?.query,
    ).toEqual({ q: "churn_flag" });
    expect(within(results).getByText("(shared)")).toBeInTheDocument();
    expect(within(results).getByText("Job summary")).toBeInTheDocument();
    expect(
      within(
        screen.getByRole("navigation", { name: "Conversations" }),
      ).queryByText("Daily chat"),
    ).not.toBeInTheDocument();

    fireEvent.click(within(results).getByRole("button"));

    await waitFor(() =>
      expect(screen.queryByRole("list", { name: "Search results" })).toBeNull(),
    );
    expect(requests.some((r) => r.path === `${ASSISTANT}/${OTHER_ID}`)).toBe(
      true,
    );
  });

  it("says when nothing matches and does not search a blank box", async () => {
    const requests = renderApp(
      backend({ conversations: [NEW_CONVERSATION], hits: [] }),
      PATH,
    );
    await openAssistant();
    fireEvent.click(
      await screen.findByRole("button", { name: "Show conversations" }),
    );
    const box = await screen.findByLabelText("Search conversations");

    fireEvent.change(box, { target: { value: "   " } });
    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(requests.some((r) => r.path === `${ASSISTANT}/search`)).toBe(false);

    fireEvent.change(box, { target: { value: "zzz" } });
    expect(
      await screen.findByText("Nothing matches.", {}, { timeout: 3000 }),
    ).toBeInTheDocument();
  });
});

const FILE_ID = "f1111111-1111-4111-8111-111111111111";
const CORE = {
  kind: "source_system",
  id: "c0000000-0000-4000-8000-000000000001",
  name: "Core Banking",
};
const FOUND = [
  {
    id: FILE_ID,
    path: "docs/README.md",
    source: CORE,
    mime: "text/markdown",
    index_status: "indexed",
    mentionable: true,
  },
  {
    id: "f2",
    path: "scan.png",
    source: { kind: "data_warehouse", id: "dw", name: "Data Warehouse" },
    mime: "image/png",
    index_status: "embedding",
    mentionable: false,
  },
];

function message(content: string, files: unknown[]) {
  return {
    id: "m1",
    role: "user",
    content,
    created_at: "2026-01-05T10:00:00Z",
    run: run(),
    sender: ADA_SENDER,
    model: null,
    fell_back: false,
    files,
  } as ConversationDetail["messages"][number];
}

describe("@mentioning Workspace files", () => {
  it("lists files when @ is typed, disables the ones without text and sends the picked ones", async () => {
    const requests = renderApp(
      backend({
        found: FOUND,
        answer: () => sse([frame("done", { run: run(), message_id: "a" })]),
      }),
      PATH,
    );
    await openAssistant();
    const input = await screen.findByLabelText("Ask the assistant");
    fireEvent.change(input, {
      target: { value: "see @do", selectionStart: 7 },
    });

    const list = await screen.findByRole("listbox", {
      name: "Workspace files",
    });
    const [readme, scan] = within(list).getAllByRole("option");
    expect(readme).toHaveTextContent("docs/README.md");
    expect(readme).toHaveTextContent("Core Banking");
    expect(readme).toHaveTextContent("MD");
    expect(scan).toHaveAttribute("aria-disabled", "true");
    expect(scan).toHaveTextContent("Indexing…");
    expect(requests.some((r) => r.path === `${API}/files/search`)).toBe(true);

    fireEvent.click(scan!);
    expect(screen.getByRole("listbox")).toBeInTheDocument();
    fireEvent.keyDown(input, { key: "Enter" });

    expect(input).toHaveValue("see @docs/README.md ");
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Remove docs/README.md" }),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() =>
      expect(
        requests.find(
          (r) => r.method === "POST" && r.path.endsWith("/messages"),
        ),
      ).toMatchObject({
        body: { content: "see @docs/README.md", file_ids: [FILE_ID] },
      }),
    );
  });

  it("starts on the first pickable row and skips disabled ones", async () => {
    renderApp(backend({ found: [FOUND[1], FOUND[0]] }), PATH);
    await openAssistant();
    const input = await screen.findByLabelText("Ask the assistant");
    fireEvent.change(input, { target: { value: "@", selectionStart: 1 } });
    const options = await screen.findAllByRole("option");
    expect(options[1]).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(input, { key: "ArrowDown" });
    expect(options[1]).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(input, { key: "Enter" });
    expect(input).toHaveValue("@docs/README.md ");
  });

  it("sends on Enter when no listed file can be picked", async () => {
    const requests = renderApp(
      backend({
        found: [FOUND[1]],
        answer: () => sse([frame("done", { run: run(), message_id: "a" })]),
      }),
      PATH,
    );
    await openAssistant();
    const input = await screen.findByLabelText("Ask the assistant");
    fireEvent.change(input, { target: { value: "@sc", selectionStart: 3 } });
    await screen.findByRole("listbox");
    expect(input).not.toHaveAttribute("aria-activedescendant");
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() =>
      expect(
        requests.some(
          (r) => r.method === "POST" && r.path.endsWith("/messages"),
        ),
      ).toBe(true),
    );
  });

  it("does not send a file whose path only starts a longer one", async () => {
    const requests = renderApp(
      backend({
        found: FOUND,
        answer: () => sse([frame("done", { run: run(), message_id: "a" })]),
      }),
      PATH,
    );
    await openAssistant();
    const input = await screen.findByLabelText("Ask the assistant");
    fireEvent.change(input, { target: { value: "@do", selectionStart: 3 } });
    await screen.findByRole("listbox");
    fireEvent.keyDown(input, { key: "Enter" });
    fireEvent.change(input, {
      target: { value: "see @docs/README.md.bak", selectionStart: 23 },
    });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() =>
      expect(
        requests.find(
          (r) => r.method === "POST" && r.path.endsWith("/messages"),
        ),
      ).toMatchObject({ body: { file_ids: [] } }),
    );
  });

  it("moves with the arrow keys and closes the list with Escape", async () => {
    renderApp(
      backend({ found: [FOUND[0], { ...FOUND[0], id: "f3", path: "b.md" }] }),
      PATH,
    );
    await openAssistant();
    const input = await screen.findByLabelText("Ask the assistant");
    fireEvent.change(input, { target: { value: "@", selectionStart: 1 } });
    const options = await screen.findAllByRole("option");
    expect(options[0]).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(input, { key: "ArrowDown" });
    expect(options[1]).toHaveAttribute("aria-selected", "true");
    expect(input).toHaveAttribute("aria-activedescendant", options[1]!.id);
    fireEvent.keyDown(input, { key: "Escape" });
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
  });

  it("shows mentions in a sent message as chips with the current name and a link, and greys out deleted files", async () => {
    renderApp(
      backend({
        conversations: [NEW_CONVERSATION],
        detail: {
          conversation: NEW_CONVERSATION,
          messages: [
            message("summarise @old.md and @gone.md", [
              {
                file_id: FILE_ID,
                name: "new.md",
                source: {
                  kind: "source_system",
                  id: CORE.id,
                  label: "Core Banking",
                },
                deleted: false,
              },
              {
                file_id: "f9",
                name: "gone.md",
                source: {
                  kind: "data_warehouse",
                  id: "dw",
                  label: "Data Warehouse",
                },
                deleted: true,
              },
            ]),
          ],
        },
      }),
      PATH,
    );
    await openAssistant();
    const link = await screen.findByRole("link", { name: "new.md" });
    expect(link).toHaveAttribute(
      "href",
      `/workspaces/${WORKSPACE_ID}?folder=systems/${CORE.id}/documents&file=${FILE_ID}`,
    );
    const gone = screen.getByText("gone.md");
    expect(gone.closest("a")).toBeNull();
    expect(gone.parentElement).toHaveTextContent("gone.md(deleted)");
  });
});
