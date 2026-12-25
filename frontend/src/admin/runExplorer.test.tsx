import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AiJob, AiJobDetail, AiJobTotals } from "../api/adminAiJobs";
import type { RunDetail, RunSummary, RunTotals } from "../api/adminRuns";
import type { Me } from "../api/queries";
import {
  json,
  apiError,
  renderApp,
  setCsrfCookie,
  type ApiRequest,
} from "../test/renderApp";

const ADMIN: Me = {
  id: "00000000-0000-4000-8000-000000000001",
  email: "root@example.com",
  display_name: "Root Admin",
  system_role: "admin",
  must_change_password: false,
};
const USER: Me = { ...ADMIN, email: "ada@example.com", system_role: "user" };

const RUN: RunSummary = {
  id: "aaaaaaaa-0000-4000-8000-000000000001",
  workspace_id: "bbbbbbbb-0000-4000-8000-000000000001",
  workspace_name: "Retail DW",
  conversation_id: "cccccccc-0000-4000-8000-000000000001",
  member_id: "dddddddd-0000-4000-8000-000000000001",
  member_email: "grace@example.com",
  status: "completed",
  prompt_version: "pv-123",
  model_name: "big-model",
  input_tokens: 30,
  output_tokens: 10,
  duration_ms: 420,
  cost: { amount: "0.00024", currency: "USD" },
  tool_call_count: 1,
  thumbs_up: 0,
  thumbs_down: 1,
  started_at: "2026-10-05T09:00:00Z",
};

const RUN_TOTALS: RunTotals = {
  runs: 151,
  incomplete: 21,
  average_duration_ms: 320,
  cost: { amount: "1.25", currency: "USD" },
  mixed_currencies: false,
  thumbs_up: 11,
  thumbs_down: 9,
};

const DETAIL: RunDetail = {
  run: RUN,
  finished_at: "2026-10-05T09:00:01Z",
  timeline: [
    {
      kind: "model",
      name: "big-model",
      status: "completed",
      duration_ms: 420,
      input_tokens: 30,
      output_tokens: 10,
      cost: RUN.cost,
      prompt: "Mail the result to [EMAIL] please",
      output: "It is Net Revenue.",
      arguments: null,
      result: null,
      tool_result: null,
      error_code: null,
      error_message: null,
    },
    {
      kind: "tool",
      name: "list_kpis",
      status: "ok",
      duration_ms: 12,
      input_tokens: null,
      output_tokens: null,
      cost: null,
      prompt: null,
      output: null,
      arguments: { limit: 5 },
      result: null,
      tool_result: null,
      error_code: null,
      error_message: null,
    },
  ],
  feedback: [
    {
      member_email: "grace@example.com",
      rating: "down",
      comment: "Missed the filter",
      updated_at: "2026-10-05T10:00:00Z",
    },
  ],
};

let toolResult: NonNullable<RunDetail["timeline"][number]["tool_result"]> | null = null;

function backend(me: Me, seen: ApiRequest[] = []) {
  return (r: ApiRequest) => {
    switch (`${r.method} ${r.path}`) {
      case "GET /api/v1/me":
        return json(me);
      case "GET /api/v1/admin/assistant/runs":
        seen.push(r);
        return json({ items: [RUN], next_cursor: null, totals: RUN_TOTALS });
      case `GET /api/v1/admin/assistant/runs/${RUN.id}`:
        return json({
          ...DETAIL,
          timeline: DETAIL.timeline.map((st) =>
            st.kind === "tool" ? { ...st, tool_result: toolResult } : st,
          ),
        });
      case "GET /api/v1/admin/workspaces":
      case "GET /api/v1/admin/users":
        return json({ items: [], next_cursor: null });
      default:
        return undefined;
    }
  };
}

let clearCookie: () => void;
beforeEach(() => {
  toolResult = null;
  clearCookie = setCsrfCookie();
});
afterEach(() => {
  clearCookie();
  vi.unstubAllGlobals();
});

function mockScrollToEnd() {
  let enter: (() => void) | undefined;
  vi.stubGlobal("IntersectionObserver", class {
    constructor(private readonly callback: (entries: { isIntersecting: boolean }[]) => void) {}
    observe(target: Element) {
      if (target.tagName === "TR") {
        enter = () => this.callback([{ isIntersecting: true }]);
      }
    }
    disconnect() {}
  });
  return async () => {
    await waitFor(() => expect(enter).toBeDefined());
    act(() => {
      enter?.();
      enter?.();
    });
  };
}

function pendingPage() {
  let resolve!: (response: Response) => void;
  const promise = new Promise<Response>((done) => { resolve = done; });
  return { promise, resolve };
}

describe("the assistant run explorer", () => {
  it("is linked from the admin navigation and lists runs", async () => {
    renderApp(backend(ADMIN), "/admin/ai-runs");

    const nav = await screen.findByRole("navigation", { name: "Administration" });
    expect(within(nav).getByRole("link", { name: "AI runs" })).toHaveAttribute(
      "href",
      "/admin/ai-runs",
    );
    const row = await screen.findByRole("row", { name: `Run ${RUN.id}` });
    expect(row).toHaveTextContent("Retail DW");
    expect(row).toHaveTextContent("grace@example.com");
    expect(row).toHaveTextContent("420 ms");
    expect(row).toHaveTextContent("30 / 10");
    expect(row).toHaveTextContent("0.000240 USD");
    expect(row).toHaveTextContent("big-model");
    expect(row).toHaveTextContent("0 up 1 down");
    expect(screen.getByRole("heading", { name: "AI runs" })).toBeInTheDocument();
  });

  async function openToolStep() {
    renderApp(backend(ADMIN), "/admin/ai-runs");
    fireEvent.click(await screen.findByRole("row", { name: `Run ${RUN.id}` }));
    const timeline = await screen.findByRole("region", { name: "Run timeline" });
    return within(timeline).getByRole("listitem", { name: "Tool call list_kpis" });
  }
  const base = { stored: true, columns: null, rows: null, row_count: null, data: null, text: null };

  it("shows a tabular stored result with its row count and the full sent tag", async () => {
    toolResult = {
      ...base,
      columns: ["region", "revenue"],
      rows: [["North", 10]],
      row_count: 1240,
      token_size: 321,
      sent_mode: "full",
    };
    const step = await openToolStep();
    expect(step).toHaveTextContent("Sent in full");
    expect(within(step).getByRole("columnheader", { name: "revenue" })).toBeInTheDocument();
    expect(within(step).getByRole("cell", { name: "North" })).toBeInTheDocument();
    expect(step).toHaveTextContent("Showing 1 of 1,240 rows");
    expect(step).toHaveTextContent("321 tokens");
  });

  it("cuts long JSON until Show all, and tags a digest", async () => {
    toolResult = {
      ...base,
      data: { note: "x".repeat(2000), tail: "THE-END" },
      token_size: 5000,
      sent_mode: "digest_over_cap",
    };
    const step = await openToolStep();
    expect(step).toHaveTextContent("Sent as digest · over 4,000 tokens");
    expect(step).not.toHaveTextContent("THE-END");
    fireEvent.click(within(step).getByRole("button", { name: "Show all" }));
    expect(step).toHaveTextContent("THE-END");
  });

  it("says no result is stored for an older run", async () => {
    toolResult = { ...base, stored: false, sent_mode: null, token_size: null };
    const step = await openToolStep();
    expect(step).toHaveTextContent("No result stored: this run is older than full tool results.");
  });

  it("shows a run's timeline, prompt version and feedback", async () => {
    renderApp(backend(ADMIN), "/admin/ai-runs");

    fireEvent.click(await screen.findByRole("row", { name: `Run ${RUN.id}` }));

    const timeline = await screen.findByRole("region", { name: "Run timeline" });
    expect(screen.getByRole("dialog")).toHaveTextContent("pv-123");
    const steps = within(timeline).getAllByRole("listitem", { name: /Model calls|Tool call/ });
    expect(steps.map((s) => s.getAttribute("aria-label"))).toEqual([
      "Model calls big-model",
      "Tool call list_kpis",
    ]);
    expect(steps[0]).toHaveTextContent("Mail the result to [EMAIL] please");
    expect(steps[0]).toHaveTextContent("30 in / 10 out tokens");
    expect(steps[1]).toHaveTextContent("12 ms");
    const feedback = screen.getByRole("region", { name: "Member feedback" });
    expect(feedback).toHaveTextContent("Thumbs down");
    expect(feedback).toHaveTextContent("grace@example.com");
    expect(feedback).toHaveTextContent("Missed the filter");
  });

  it("sends the chosen filters to the API", async () => {
    const seen: ApiRequest[] = [];
    renderApp(backend(ADMIN, seen), "/admin/ai-runs");
    await screen.findByRole("row", { name: `Run ${RUN.id}` });

    fireEvent.click(screen.getByRole("button", { name: "Status" }));
    fireEvent.click(screen.getByRole("button", { name: "Failed" }));

    await screen.findByRole("row", { name: `Run ${RUN.id}` });
    await waitFor(() => expect(seen.some((r) => r.query.status === "failed")).toBe(true));
  });

  it("keeps the first page and server totals after a failed scroll, then retries the same cursor", async () => {
    const scroll = mockScrollToEnd();
    const older = { ...RUN, id: "older-run" };
    const requestPage = vi.fn<(r: ApiRequest) => Response | Promise<Response>>();
    const base = backend(ADMIN);
    const pending = pendingPage();
    requestPage
      .mockImplementationOnce(() => pending.promise)
      .mockReturnValueOnce(json({ items: [older], next_cursor: null, totals: null }));
    renderApp((r) => {
      if (r.path !== "/api/v1/admin/assistant/runs") return base(r);
      return r.query.cursor
        ? requestPage(r)
        : json({ items: [RUN], next_cursor: "older", totals: RUN_TOTALS });
    }, "/admin/ai-runs");

    await screen.findByRole("row", { name: `Run ${RUN.id}` });
    const summary = screen.getByLabelText("Summary");
    expect(within(summary).getByText("151")).toBeInTheDocument();
    expect(within(summary).getByText("320 ms")).toBeInTheDocument();
    await scroll();
    expect(await screen.findByText("Loading more…")).toBeInTheDocument();
    expect(requestPage).toHaveBeenCalledTimes(1);
    expect(within(summary).getByText("151")).toBeInTheDocument();

    pending.resolve(apiError(503, "unavailable", "Temporarily unavailable"));
    const retry = await screen.findByRole("button", { name: "Try again" });
    expect(screen.getByRole("alert")).toHaveTextContent("Temporarily unavailable");
    expect(screen.getByRole("row", { name: `Run ${RUN.id}` })).toBeInTheDocument();
    fireEvent.click(retry);
    expect(await screen.findByRole("row", { name: `Run ${older.id}` })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    expect(requestPage.mock.calls.map(([r]) => r.query.cursor)).toEqual(["older", "older"]);
    expect(within(summary).getByText("151")).toBeInTheDocument();
  });

  it("tells other users the page is for administrators", async () => {
    renderApp(backend(USER), "/admin/ai-runs");

    expect(await screen.findByText("Only an administrator can see this page.")).toBeInTheDocument();
  });
});

const JOB: AiJob = {
  key: "dddddddd-0000-4000-8000-0000000000aa",
  feature: "pii_scan",
  target: "Scan Retail DW",
  job_id: "dddddddd-0000-4000-8000-0000000000aa",
  workspace_id: "bbbbbbbb-0000-4000-8000-000000000001",
  workspace_name: "Retail DW",
  started_by: "grace@example.com",
  member_count: null,
  started_at: "2026-10-05T09:00:00Z",
  status: "partial",
  error: null,
  calls: 4,
  failed_calls: 1,
  duration_ms: 8400,
  input_tokens: 1200,
  output_tokens: 300,
  cost: null,
  models: ["small-model", "big-model"],
};
const JOB_TOTALS: AiJobTotals = {
  jobs: 233,
  calls: 592,
  failed_calls: 54,
  input_tokens: 150_000,
  output_tokens: 2400,
  cost: { amount: "12", currency: "USD" },
  mixed_currencies: false,
  priced_jobs: 192,
};
const SEARCH: AiJob = {
  ...JOB,
  key: "search:bbbbbbbb-0000-4000-8000-000000000001:2026-10-05",
  feature: "search",
  target: null,
  job_id: null,
  started_by: "3 members",
  member_count: 3,
  status: "completed",
  failed_calls: 0,
  cost: { amount: "0.0012", currency: "USD" },
};
const JOB_DETAIL: AiJobDetail = {
  job: JOB,
  models: [
    {
      role: "classifier",
      model_name: "small-model",
      calls: 3,
      failed_calls: 0,
      avg_latency_ms: 900,
      input_tokens: 900,
      output_tokens: 100,
      cost: { amount: "0.0005", currency: "USD" },
    },
    {
      role: "reasoner",
      model_name: "big-model",
      calls: 1,
      failed_calls: 1,
      avg_latency_ms: null,
      input_tokens: 300,
      output_tokens: 200,
      cost: null,
    },
  ],
  failed_calls: [
    { at: "2026-10-05T09:00:05Z", error_code: "rate_limited", role: "reasoner", model_name: "big-model" },
  ],
};

const seenKeys: string[] = [];

function jobsBackend(seen: ApiRequest[] = []) {
  const base = backend(ADMIN);
  return (r: ApiRequest) => {
    switch (`${r.method} ${r.path}`) {
      case "GET /api/v1/admin/ai/jobs":
        seen.push(r);
        return json({ items: [JOB, SEARCH], next_cursor: null, totals: JOB_TOTALS });
      case `GET /api/v1/admin/ai/jobs/${JOB.key}`:
        return json(JOB_DETAIL);
      case `GET /api/v1/admin/ai/jobs/${encodeURIComponent(SEARCH.key)}`:
      case `GET /api/v1/admin/ai/jobs/${SEARCH.key}`:
        seenKeys.push(r.path);
        return json({ ...JOB_DETAIL, job: SEARCH, failed_calls: [] });
      default:
        return base(r);
    }
  };
}

describe("the Jobs & search tab", () => {
  it("lists jobs and search rows with a summary", async () => {
    renderApp(jobsBackend(), "/admin/ai-runs");
    fireEvent.mouseDown(await screen.findByRole("tab", { name: /Jobs & search/ }), { button: 0 });

    const job = await screen.findByRole("row", { name: `Job ${JOB.key}` });
    expect(job).toHaveTextContent("PII scan");
    expect(job).toHaveTextContent("Scan Retail DW");
    expect(job).toHaveTextContent("grace@example.com");
    expect(job).toHaveTextContent("1 failed");
    expect(job).toHaveTextContent("8.4 s");
    expect(job).toHaveTextContent("1.2k / 300");
    expect(job).toHaveTextContent("unpriced");
    expect(job).toHaveTextContent("small-model");
    const search = screen.getByRole("row", { name: `Job ${SEARCH.key}` });
    expect(search).toHaveTextContent("Document search");
    expect(search).toHaveTextContent("3 members");
    expect(search).toHaveTextContent("0.001200 USD");
    const summary = screen.getByLabelText("Summary");
    expect(within(summary).getByText("592")).toBeInTheDocument();
    expect(within(summary).getByText("priced jobs only")).toBeInTheDocument();
  });

  it("sends the chosen filters to the API", async () => {
    const seen: ApiRequest[] = [];
    renderApp(jobsBackend(seen), "/admin/ai-runs");
    fireEvent.mouseDown(await screen.findByRole("tab", { name: /Jobs & search/ }), { button: 0 });
    await screen.findByRole("row", { name: `Job ${JOB.key}` });

    const filters = screen.getByRole("search", { name: "Filter jobs" });
    fireEvent.click(within(filters).getByRole("button", { name: "Feature" }));
    fireEvent.click(screen.getByRole("button", { name: "Document search" }));
    fireEvent.click(within(filters).getByRole("button", { name: "Status" }));
    fireEvent.click(screen.getByRole("button", { name: "Partial" }));

    await screen.findByRole("row", { name: `Job ${JOB.key}` });
    await waitFor(() => {
      expect(seen.some((r) => r.query.feature === "search" && r.query.status === "partial")).toBe(true);
    });
  });

  it("shows a job's calls by model, an unpriced cost and its errors", async () => {
    renderApp(jobsBackend(), "/admin/ai-runs");
    fireEvent.mouseDown(await screen.findByRole("tab", { name: /Jobs & search/ }), { button: 0 });

    fireEvent.click(await screen.findByRole("row", { name: `Job ${JOB.key}` }));

    const calls = await screen.findByRole("region", { name: "Calls by model" });
    expect(within(calls).getByText("classifier")).toBeInTheDocument();
    expect(calls).toHaveTextContent("small-model");
    expect(calls).toHaveTextContent("0.000500 USD");
    expect(calls).toHaveTextContent("unpriced");
    expect(screen.getByRole("region", { name: "Token share" })).toHaveTextContent("67%");
    const errors = screen.getByRole("region", { name: "Errors" });
    expect(errors).toHaveTextContent("rate_limited");
    expect(errors).toHaveTextContent("big-model");
  });

  it("shows both tabs' counts", async () => {
    renderApp(jobsBackend(), "/admin/ai-runs");

    expect(await screen.findByRole("tab", { name: /Jobs & search\s*233/ })).toBeInTheDocument();
    expect(await screen.findByRole("tab", { name: /Assistant runs\s*151/ })).toBeInTheDocument();
  });

  it("loads older jobs on scroll and starts a new list when a filter changes", async () => {
    const scroll = mockScrollToEnd();
    const pending = pendingPage();
    const base = jobsBackend();
    const seen = renderApp((r) => {
      if (r.path !== "/api/v1/admin/ai/jobs") return base(r);
      if (r.query.feature === "search") return pending.promise;
      if (r.query.cursor) return json({ items: [SEARCH], next_cursor: null, totals: null });
      return json({ items: [JOB], next_cursor: "older-jobs", totals: JOB_TOTALS });
    }, "/admin/ai-runs");
    fireEvent.mouseDown(await screen.findByRole("tab", { name: /Jobs & search/ }), { button: 0 });
    await screen.findByRole("row", { name: `Job ${JOB.key}` });
    expect(seen.filter((r) => r.query.cursor === "older-jobs")).toHaveLength(0);
    await scroll();
    await screen.findByRole("row", { name: `Job ${SEARCH.key}` });
    expect(seen.filter((r) => r.query.cursor === "older-jobs")).toHaveLength(1);

    fireEvent.click(within(screen.getByRole("search", { name: "Filter jobs" }))
      .getByRole("button", { name: "Feature" }));
    fireEvent.click(screen.getByRole("button", { name: "Document search" }));
    await waitFor(() => {
      const filtered = seen.filter((r) => r.query.feature === "search");
      expect(filtered).toHaveLength(1);
      expect(filtered[0]?.query.cursor).toBeUndefined();
    });
    expect(screen.getByRole("row", { name: `Job ${JOB.key}` })).toBeInTheDocument();
    pending.resolve(json({ items: [SEARCH], next_cursor: null, totals: { ...JOB_TOTALS, jobs: 4 } }));
    await waitFor(() => expect(screen.queryByRole("row", { name: `Job ${JOB.key}` })).not.toBeInTheDocument());
    expect(within(screen.getByLabelText("Summary")).getByText("4")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Jobs & search\s*233/ })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    await screen.findByRole("row", { name: `Job ${JOB.key}` });
    expect(screen.queryByRole("row", { name: `Job ${SEARCH.key}` })).not.toBeInTheDocument();
    expect(seen.filter((r) => r.query.cursor === "older-jobs")).toHaveLength(1);
  });

  it("opens a search row, asks for its key and notes the per-day grouping", async () => {
    renderApp(jobsBackend(), "/admin/ai-runs");
    fireEvent.mouseDown(await screen.findByRole("tab", { name: /Jobs & search/ }), { button: 0 });

    fireEvent.click(await screen.findByRole("row", { name: `Job ${SEARCH.key}` }));

    expect(await screen.findByText(/grouped per Workspace per day/)).toBeInTheDocument();
    expect(seenKeys.length).toBeGreaterThan(0);
  });
});

describe("jobs with no model call, and the refresh button", () => {
  const QUEUED: AiJob = {
    ...JOB,
    key: "dddddddd-0000-4000-8000-0000000000bb",
    job_id: "dddddddd-0000-4000-8000-0000000000bb",
    status: "failed",
    error: "No model is set for the agent.",
    calls: 0,
    failed_calls: 0,
    duration_ms: 0,
    input_tokens: 0,
    output_tokens: 0,
    models: [],
  };

  function backendWith(seen: ApiRequest[], detail = false) {
    const base = jobsBackend(seen);
    return (r: ApiRequest) => {
      const route = `${r.method} ${r.path}`;
      if (route === "GET /api/v1/admin/ai/jobs") {
        seen.push(r);
        return json({ items: [QUEUED], next_cursor: null, totals: JOB_TOTALS });
      }
      if (detail && route === `GET /api/v1/admin/ai/jobs/${QUEUED.key}`) {
        seen.push(r);
        return json({ job: QUEUED, models: [], failed_calls: [] });
      }
      return base(r);
    };
  }

  it("shows a job with 0 calls and the details page says there were no model calls", async () => {
    renderApp(backendWith([], true), "/admin/ai-runs");
    fireEvent.mouseDown(await screen.findByRole("tab", { name: /Jobs & search/ }), { button: 0 });

    const row = await screen.findByRole("row", { name: `Job ${QUEUED.key}` });
    expect(row).toHaveTextContent("failed");
    expect(row).toHaveTextContent("0");
    fireEvent.click(row);

    expect(await screen.findByText("No model calls.")).toBeInTheDocument();
    expect(screen.getByText("No model is set for the agent.")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Calls by model" })).not.toBeInTheDocument();
  });

  it("refreshes the list in place and keeps the filters", async () => {
    const seen: ApiRequest[] = [];
    renderApp(backendWith(seen), "/admin/ai-runs");
    fireEvent.mouseDown(await screen.findByRole("tab", { name: /Jobs & search/ }), { button: 0 });
    await screen.findByRole("row", { name: `Job ${QUEUED.key}` });
    const filters = screen.getByRole("search", { name: "Filter jobs" });
    fireEvent.click(within(filters).getByRole("button", { name: "Status" }));
    fireEvent.click(screen.getByRole("button", { name: "Failed" }));
    await waitFor(() => expect(seen.some((r) => r.query.status === "failed")).toBe(true));
    const before = seen.length;

    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));

    await waitFor(() => expect(seen.length).toBeGreaterThan(before));
    expect(seen[seen.length - 1]!.query.status).toBe("failed");
  });

  it("refreshes the job on its details page", async () => {
    const seen: ApiRequest[] = [];
    renderApp(backendWith(seen, true), "/admin/ai-runs");
    fireEvent.mouseDown(await screen.findByRole("tab", { name: /Jobs & search/ }), { button: 0 });
    fireEvent.click(await screen.findByRole("row", { name: `Job ${QUEUED.key}` }));
    await screen.findByText("No model calls.");
    const detailCalls = () => seen.filter((r) => r.path.endsWith(QUEUED.key)).length;
    const before = detailCalls();

    const sheet = screen.getByRole("dialog");
    fireEvent.click(within(sheet).getByRole("button", { name: "Refresh" }));

    await waitFor(() => expect(detailCalls()).toBeGreaterThan(before));
  });
});
