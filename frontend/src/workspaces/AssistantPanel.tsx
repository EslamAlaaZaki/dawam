"use client";

import { AI_OFF_REASON, AiButton, useWorkspaceAiOff } from "./WorkspaceAiControls";

import {
  ArrowRight,
  ArrowUp,
  ChartColumn,
  Check,
  ChevronDown,
  ChevronRight,
  CirclePlay,
  Database,
  FileSearch,
  FileText,
  Globe,
  Link,
  ListChecks,
  Loader2,
  MessageCircleQuestion,
  PanelRightClose,
  PanelRightOpen,
  Plus,
  RotateCcw,
  Sparkles,
  Square,
  SquareTerminal,
  ThumbsDown,
  Trash2,
  ThumbsUp,
  Users,
  Workflow,
  Wrench,
  X,
  type LucideIcon,
} from "lucide-react";
import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";

import {
  useConversation,
  useConversations,
  useCreateConversation,
  useDeleteConversation,
  useRateAnswer,
  useRetryAnswer,
  useSendMessage,
  useShareConversation,
  useSearchWorkspaceFiles,
  useStopResponse,
  useStreamAnswer,
  type AnswerEvent,
  type FoundFile,
  type ChatMessage,
  type PageContext,
  type Run,
  type ToolCall,
} from "../api/assistant";
import { ApiError } from "../api/client";
import { useMe } from "../api/queries";
import { ConfirmDialog } from "../components/entity/ConfirmDialog";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from "../components/ui/dropdown-menu";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "../components/ui/popover";
import { Switch } from "../components/ui/switch";
import { Textarea } from "../components/ui/textarea";
import {
  isActive,
  useAnswerJob,
  useCancelJob,
  useJob,
  type Job,
} from "../api/jobs";
import {
  useWorkspaceAiSettings,
  type WorkspaceModel,
} from "../api/workspaceAi";
import { allows, type Workspace } from "../api/workspaces";
import { cn } from "../lib/utils";
import { Avatar, Markdown, MessageTime } from "./chatParts";
import {
  ConversationSearchBox,
  ConversationSearchResults,
  useSearchTerm,
} from "./ConversationSearch";
import {
  MentionList,
  MessageText,
  PickedFiles,
  mentionAt,
  mentionsPath,
  optionId,
  unavailable,
} from "./FileMentions";
import type { AssistantRequest } from "./assistantRequests";
import {
  ErrorText,
  Hint,
  checkLabelClasses,
  h3Classes,
  monoClasses,
} from "./parts";

/** Wide enough to show the Conversation list beside the chat rather than as a drawer. */
const WIDE = "(min-width: 1024px)";

function isWide(): boolean {
  return (
    typeof window !== "undefined" && window.matchMedia?.(WIDE).matches === true
  );
}

/** A step of a running answer, as its live step line shows it. */
interface Step {
  label: string;
  icon: LucideIcon;
  /** What the step works on (a query, a page, a file), in mono. */
  detail?: string;
}

const THINKING: Step = { label: "Thinking", icon: Sparkles };

/** Each kind of step: the tools that make it, and the arguments its detail comes from. */
const STEP_KINDS: readonly {
  label: string;
  icon: LucideIcon;
  tools: readonly string[];
  detail?: readonly string[];
}[] = [
  { label: "Searching the web", icon: Globe, tools: ["web_search"], detail: ["query"] },
  { label: "Reading a web page", icon: Link, tools: ["web_fetch"], detail: ["url"] },
  {
    label: "Reading a file",
    icon: FileText,
    tools: ["read_file", "query_file", "list_files", "describe_image"],
    detail: ["path", "name"],
  },
  {
    label: "Searching documents",
    icon: FileSearch,
    tools: ["search_documents", "search_workspace"],
    detail: ["query"],
  },
  {
    label: "Reading the source schema",
    icon: Database,
    tools: [
      "get_schema",
      "find_columns",
      "get_relationships",
      "find_relationships",
      "get_snapshot_diff",
    ],
    detail: ["table", "query"],
  },
  {
    label: "Running a source query",
    icon: SquareTerminal,
    tools: ["run_source_query"],
    detail: ["sql"],
  },
  {
    label: "Looking at profiling",
    icon: ChartColumn,
    tools: ["get_profile", "get_pii_findings"],
    detail: ["table"],
  },
  {
    label: "Checking the Model",
    icon: Workflow,
    tools: [
      "get_object",
      "explore_graph",
      "compare_objects",
      "list_kpis",
      "workspace_overview",
      "get_activity",
      "get_jobs",
    ],
  },
  {
    label: "Running checks",
    icon: ListChecks,
    tools: ["run_validation", "explain_check", "evaluate_dw", "get_score"],
  },
  {
    label: "Starting a job",
    icon: CirclePlay,
    tools: [
      "start_job",
      "generate_dw_schema",
      "start_kpi_auto_link",
      "reindex_documents",
    ],
    detail: ["title"],
  },
  {
    label: "Waiting for your reply",
    icon: MessageCircleQuestion,
    tools: ["ask_member"],
  },
];

/** The step a tool call makes, from its name alone; any other tool is "Working". */
function stepOf(name: string, args: Record<string, unknown>): Step {
  const kind = STEP_KINDS.find((k) => k.tools.includes(name));
  if (!kind) {
    return { label: "Working", icon: Wrench };
  }
  const detail = kind.detail
    ?.map((key) => args[key])
    .find((value): value is string => typeof value === "string" && value !== "");
  return { label: kind.label, icon: kind.icon, detail: detail?.split("\n")[0] };
}

/** The answer running in the open conversation, as its stream tells it. */
interface Live {
  messageId: string | null;
  text: string;
  /** The current step; none while the answer's text comes. */
  step: Step | null;
  /** The model's reasoning for the current step only, when its model shows it. */
  reasoning: string;
  tools: ToolCall[];
}

/** How long to wait before following an answer again once its stream dropped; it doubles
 * with each drop in a row that brought no event, up to `MAX_RECONNECT_MS`. */
const RECONNECT_MS = 1000;
const MAX_RECONNECT_MS = 15000;
/** After this many drops in a row with no event, stop following; the saved state shows. */
const MAX_DROPS = 5;

const LIVE_START: Live = {
  messageId: null,
  text: "",
  step: THINKING,
  reasoning: "",
  tools: [],
};

/** `live` after one more event: each step replaces the last. */
function followed(live: Live, event: AnswerEvent): Live {
  switch (event.type) {
    case "started":
      return { ...LIVE_START, messageId: event.messageId };
    case "text":
      return { ...live, text: live.text + event.text, step: null, reasoning: "" };
    case "reasoning":
      return live.step
        ? { ...live, reasoning: live.reasoning + event.text }
        : { ...live, step: THINKING, reasoning: event.text };
    case "step":
      return {
        ...live,
        step: stepOf(event.name, event.arguments),
        reasoning: "",
      };
    case "tool":
      return {
        ...live,
        tools: [...live.tools, event.call],
        step: THINKING,
        reasoning: "",
      };
    case "done":
      return { ...live, step: null, reasoning: "" };
  }
}

/** A message the member just sent (or retried): its question until the thread has it. */
interface Sent {
  conversationId: string;
  question: string;
  askedAt: string;
  /** Known once the server took it. */
  runId: string | null;
  messageId: string | null;
}

const PLAN_MARKS = {
  pending: { mark: "○", label: "to do", tone: "text-muted-foreground" },
  in_progress: { mark: "◐", label: "in progress", tone: "text-primary" },
  done: { mark: "●", label: "done", tone: "text-success-strong" },
  failed: { mark: "✕", label: "failed", tone: "text-danger-strong" },
  skipped: { mark: "–", label: "skipped", tone: "text-muted-foreground" },
} as const;

/** The job's todo list, as the job writes and updates it. */
function JobPlan({ plan }: { plan: NonNullable<Job["plan"]> }) {
  return (
    <ol aria-label="Job plan" className="m-0 w-full list-none space-y-1 p-0">
      {plan.map((step) => {
        const state = PLAN_MARKS[step.status];
        return (
          <li key={step.id} className="flex items-baseline gap-2">
            <span aria-hidden className={state.tone}>
              {state.mark}
            </span>
            <span
              className={cn(
                (step.status === "done" || step.status === "skipped") &&
                  "text-muted-foreground",
                step.status === "skipped" && "line-through",
              )}
            >
              {step.text}
            </span>
            <span className="sr-only">{state.label}</span>
          </li>
        );
      })}
    </ol>
  );
}

/** A long task the assistant handed to a background job: its status and progress, live. */
function JobProgress({
  workspaceId,
  jobId,
  title: label,
  link,
}: {
  workspaceId: string;
  jobId: string;
  title?: string;
  /** Where the job's output is reviewed, e.g. a Layer's Model > Suggested. */
  link?: { href: string; label: string };
}) {
  const job = useJob(jobId);
  const cancel = useCancelJob(workspaceId);
  const answer = useAnswerJob(workspaceId);
  const aiOff = useWorkspaceAiOff(workspaceId);
  const [reply, setReply] = useState("");
  const current = job.data;
  if (!label && (job.isError || (current && current.workspace_id !== workspaceId))) {
    return <ErrorText>Could not open this job in the Workspace.</ErrorText>;
  }
  const title = label ?? current?.title ?? "Job";
  if (link) {
    return <ReviewJobCard title={title} status={current?.status} link={link} />;
  }
  return (
    <div
      className="flex flex-wrap items-center gap-2 rounded-md border border-border bg-surface-raised px-3 py-2 text-sm"
      role="status"
      aria-label={`Job: ${title}`}
    >
      <strong className="font-semibold">{title}</strong>{" "}
      {current ? (
        <>
          <Badge>{current.status}</Badge>
          <progress
            max={100}
            value={current.progress}
            aria-label="Job progress"
            className="h-1.5 w-24 accent-primary"
          />
          {isActive(current) && (
            <Button
              type="button"
              size="sm"
              onClick={() => cancel.mutate(jobId)}
            >
              Cancel job
            </Button>
          )}
          {current.plan && current.plan.length > 0 && (
            <JobPlan plan={current.plan} />
          )}
          {current.error && (
            <p className="w-full text-danger-strong">{current.error}</p>
          )}

          {current.status === "paused" && current.question && (
            <form
              className="flex w-full flex-col gap-2"
              aria-label="Answer the job"
              onSubmit={(event) => {
                event.preventDefault();
                const text = reply.trim();
                if (text && !aiOff) {
                  answer.mutate(
                    { jobId, answer: text },
                    { onSuccess: () => setReply("") },
                  );
                }
              }}
            >
              <p className="font-medium">{current.question}</p>
              <Textarea
                aria-label="Your answer"
                disabled={aiOff}
                placeholder={aiOff ? AI_OFF_REASON : undefined}
                value={reply}
                onChange={(event) => setReply(event.target.value)}
                rows={2}
              />
              {answer.error && <ErrorText>{answer.error.message}</ErrorText>}
              <div className="flex gap-2">
                {current.question.startsWith("May I ") && (
                  <>
                    <AiButton
                      off={aiOff}
                      type="button"
                      size="sm"
                      disabled={answer.isPending}
                      onClick={() => answer.mutate({ jobId, answer: "Yes" })}
                    >
                      Approve
                    </AiButton>
                    <AiButton
                      off={aiOff}
                      type="button"
                      size="sm"
                      variant="secondary"
                      disabled={answer.isPending}
                      onClick={() => answer.mutate({ jobId, answer: "No" })}
                    >
                      Decline
                    </AiButton>
                  </>
                )}
                <AiButton
                  off={aiOff}
                  type="submit"
                  size="sm"
                  disabled={!reply.trim() || answer.isPending}
                >
                  Send answer
                </AiButton>
              </div>
            </form>
          )}
        </>
      ) : (
        <span className="text-muted-foreground">starting</span>
      )}
    </div>
  );
}

const LAYERS: Record<string, string> = { core: "Core", mart: "Mart" };

/** The jobs a reply started: a long task (`start_job`), or a DW generation run
 * (`generate_dw_schema`), whose card links to its Layer's Model > Suggested. */
type StartedJob = { id: string; title: string; link?: { href: string; label: string } };

/** A job whose output is reviewed elsewhere (DW generation): spinner or check, its title, a
 * Running or Finished badge, and the link to where its suggestions wait. */
function ReviewJobCard({
  title,
  status,
  link,
}: {
  title: string;
  status: string | undefined;
  link: { href: string; label: string };
}) {
  const running = status === undefined || ["queued", "running", "paused"].includes(status);
  const failed = status === "failed" || status === "cancelled";
  return (
    <div
      role="status"
      aria-label={`Job: ${title}`}
      className="flex flex-col gap-1.5 rounded-lg border border-border bg-surface-raised p-2.5 text-sm"
    >
      <div className="flex items-center gap-2">
        {running ? (
          <Loader2 aria-hidden className="size-4 shrink-0 text-info motion-safe:animate-spin" />
        ) : (
          <Check aria-hidden className="size-3.5 shrink-0" />
        )}
        <strong className="font-semibold">{title}</strong>
        <Badge
          variant={running ? "info" : failed ? "danger" : "success"}
          className="ms-auto"
        >
          {running ? "Running" : failed ? "Failed" : "Finished"}
        </Badge>
      </div>
      <a
        href={link.href}
        className="inline-flex items-center gap-1 self-start font-medium text-primary hover:underline"
      >
        {link.label}
        <ArrowRight aria-hidden className="size-3.5" />
      </a>
    </div>
  );
}

function jobsOf(tools: readonly ToolCall[]): StartedJob[] {
  return tools.flatMap((tool): StartedJob[] => {
    if (tool.name === "start_job" && typeof tool.result?.job_id === "string") {
      return [{ id: tool.result.job_id, title: String(tool.result.title ?? "Assistant job") }];
    }
    const layer = String(tool.result?.layer ?? "");
    if (
      tool.name === "generate_dw_schema" &&
      typeof tool.result?.job_id === "string" &&
      LAYERS[layer]
    ) {
      return [
        {
          id: tool.result.job_id,
          title: String(tool.result.title ?? `Generate the ${LAYERS[layer]} layer`),
          link: {
            href: `?folder=dw/${layer}/model&tab=suggested`,
            label: `Open ${LAYERS[layer]} › Model › Suggested`,
          },
        },
      ];
    }
    return [];
  });
}

function canWrite(tools: readonly ToolCall[]) {
  return tools.some(
    (tool) =>
      tool.name === "run_source_query" && tool.result?.can_write === true,
  );
}

const SEARCH_PROVIDERS: Record<string, string> = {
  searxng: "SearXNG",
  langsearch: "LangSearch",
};

/** What a reply sent to the web: each search query (as sent, values removed) and each page read. */
interface WebStep {
  kind: "search" | "page";
  label: string;
  detail: string;
}

function webOf(tools: readonly ToolCall[]): WebStep[] {
  return tools.flatMap((tool): WebStep[] => {
    if (tool.name === "web_search" && typeof tool.result?.query === "string") {
      const provider = String(tool.result.provider ?? "");
      return [
        {
          kind: "search",
          label: `Searched the web (${tool.result.provider_label ?? SEARCH_PROVIDERS[provider] ?? provider})`,
          detail: tool.result.query,
        },
      ];
    }
    if (tool.name === "web_fetch" && typeof tool.result?.url === "string") {
      const label =
        tool.result.reader !== "builtin" && typeof tool.result.reader_label === "string"
          ? `Read a web page (${tool.result.reader_label})`
          : tool.result.reader === "jina"
          ? "Read a web page (Jina)"
          : tool.result.reader === "crawl4ai"
            ? "Read a web page (Crawl4AI)"
            : "Read a web page";
      return [
        {
          kind: "page",
          label,
          detail: tool.result.url,
        },
      ];
    }
    return [];
  });
}

/** "Searched the web 2 times · read 3 pages": a finished reply's web access, in one line. */
function webSummary(web: readonly WebStep[]) {
  const searches = web.filter((item) => item.kind === "search").length;
  const pages = web.length - searches;
  const text = [
    searches > 0 &&
      `searched the web ${searches} ${searches === 1 ? "time" : "times"}`,
    pages > 0 && `read ${pages} ${pages === 1 ? "page" : "pages"}`,
  ]
    .filter(Boolean)
    .join(" · ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/**
 * The one live step line of a running answer: an icon chip, the shimmering step and what it
 * works on. The model's reasoning for this step, when its model shows it, opens under it.
 */
function StepLine({ step, reasoning }: { step: Step; reasoning: string }) {
  const Icon = step.icon;
  return (
    <div className="flex flex-col gap-1.5">
      <p aria-live="polite" className="flex min-w-0 items-center gap-2 text-sm">
        <span
          aria-hidden
          className={cn(
            "flex size-5 shrink-0 items-center justify-center rounded-md [&_svg]:size-3",
            step === THINKING
              ? "bg-ai-gradient text-white"
              : "bg-muted text-muted-foreground",
          )}
        >
          <Icon />
        </span>
        <span className="ai-shimmer shrink-0 font-medium">{step.label}…</span>
        {step.detail && (
          <span
            className={cn("truncate text-xs text-muted-foreground", monoClasses)}
          >
            {step.detail}
          </span>
        )}
      </p>
      {reasoning && (
        <p
          aria-label="Reasoning"
          className="ms-2.5 max-h-48 overflow-y-auto border-s-2 border-border ps-3 text-sm whitespace-pre-wrap text-muted-foreground"
        >
          {reasoning}
        </p>
      )}
    </div>
  );
}

/** The reply being written, from its stream (or still connecting: thinking). */
function LiveReply({
  live,
  at,
  workspaceId,
}: {
  live: Live | null;
  at: string;
  workspaceId: string;
}) {
  const { text, step, reasoning, tools } = live ?? LIVE_START;
  return (
    <Bubble email={null} at={at} busy>
      {text && <Markdown>{text}</Markdown>}
      {step && <StepLine step={step} reasoning={reasoning} />}
      <ToolNotes tools={tools} workspaceId={workspaceId} live />
    </Bubble>
  );
}

/** Documents (or tools) whose text looked like a prompt injection; the model still saw it, with a warning. */
function flaggedOf(tools: readonly ToolCall[]) {
  return [...new Set(tools.flatMap((tool) => tool.flagged ?? []))];
}

/**
 * What a reply's tools left for the member to see: the jobs it started, what it sent to the
 * web, a warning when a Connection's user can write and the documents flagged as possible
 * injections. The tool
 * calls themselves are not shown. While the reply is `live`, its web steps are left to the
 * step line; once it is done they fold into one closed line that opens on the full list.
 */
function ToolNotes({
  tools,
  workspaceId,
  live = false,
}: {
  tools: readonly ToolCall[];
  workspaceId: string;
  live?: boolean;
}) {
  const web = webOf(tools);
  return (
    <>
      {jobsOf(tools).map((job) => (
        <JobProgress
          key={job.id}
          workspaceId={workspaceId}
          jobId={job.id}
          title={job.title}
          link={job.link}
        />
      ))}
      {!live && web.length > 0 && (
        <details className="group/web">
          <summary className="flex w-fit cursor-pointer list-none items-center gap-1 rounded-md text-xs font-medium text-muted-foreground transition-colors duration-120 hover:text-foreground [&::-webkit-details-marker]:hidden">
            <ChevronRight
              aria-hidden
              className="size-3.5 transition-transform duration-120 group-open/web:rotate-90"
            />
            {webSummary(web)}
          </summary>
          <ul
            aria-label="Web access"
            className="mt-1.5 flex flex-col gap-1 rounded-md border border-border bg-muted px-3 py-2 text-sm text-muted-foreground"
          >
            {web.map((item, index) => (
              <li key={index}>
                {item.label}:{" "}
                <span className="break-all text-foreground">
                  {item.detail}
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}
      {canWrite(tools) && (
        <p
          role="alert"
          className="rounded-md border border-warning/40 bg-warning-subtle px-3 py-2 text-sm text-foreground"
        >
          Warning: the database user of this Connection can change data. The
          assistant only runs read-only SELECT queries, but an owner should give
          DAWAM a read-only user.
        </p>
      )}
      {flaggedOf(tools).length > 0 && (
        <p
          role="alert"
          className="rounded-md border border-warning/40 bg-warning-subtle px-3 py-2 text-sm text-foreground"
        >
          Possible prompt injection in{" "}
          {flaggedOf(tools).map((name, index) => (
            <span key={name}>
              {index > 0 && ", "}
              <strong className="font-medium">{name}</strong>
            </span>
          ))}
          . The text was still used, marked as untrusted. Check the source
          before relying on this answer.
        </p>
      )}
    </>
  );
}

/** Why the assistant could not answer, shown in place of the answer. */
function FailureNote({ run }: { run: Run }) {
  if (run.status !== "failed") {
    return null;
  }
  return (
    <ErrorText>
      The assistant could not answer:{" "}
      {run.error_message ?? "an unknown problem"}
    </ErrorText>
  );
}

/** A small card for a reply's stop and limit hints. */
const noteClasses =
  "rounded-md border border-border bg-surface-raised px-3 py-2 text-xs";

/** How a run ended, when that is worth saying. */
function RunNotes({ run, workspaceId }: { run: Run; workspaceId: string }) {
  return (
    <>
      <ToolNotes tools={run.tool_calls} workspaceId={workspaceId} />
      {run.status === "cancelled" && (
        <Hint className={noteClasses}>Stopped.</Hint>
      )}
      {run.status === "tool_limit" && (
        <Hint className={noteClasses}>
          Stopped using tools: the limit for one request was reached.
        </Hint>
      )}
      <FailureNote run={run} />
    </>
  );
}

function hasNotes(run: Run | null | undefined): boolean {
  return (
    !!run &&
    (["cancelled", "tool_limit", "failed"].includes(run.status) ||
      jobsOf(run.tool_calls).length > 0 ||
      webOf(run.tool_calls).length > 0 ||
      canWrite(run.tool_calls) ||
      flaggedOf(run.tool_calls).length > 0)
  );
}

/**
 * One message. A member's message is a bubble on the right, under who sent it and when. The
 * assistant's reply (`email` null) flows beside the ✦ avatar, with its time, model and
 * `actions` (the rating) in a quiet row under it. A model that took over from the one picked
 * is named `<model> (fallback)`.
 */
function Bubble({
  email,
  at,
  model = null,
  fellBack = false,
  busy = false,
  actions = null,
  aside = null,
  mine = false,
  children,
}: {
  email: string | null;
  /** On a member's message: a control shown beside it (Retry). */
  aside?: ReactNode;
  /** On a member's message: the viewer sent it, so it is labelled "You". */
  mine?: boolean;
  at: string;
  /** On a reply: the model that answered. */
  model?: string | null;
  /** On a reply: `model` is a fallback that took over from the one picked. */
  fellBack?: boolean;
  busy?: boolean;
  /** On a reply: what can be done with it, shown before its time. */
  actions?: ReactNode;
  children: ReactNode;
}) {
  if (email !== null) {
    return (
      <li
        aria-label={mine ? "Message from you" : `Message from ${email}`}
        className="flex flex-row-reverse gap-3 ps-12"
      >
        <Avatar email={email} />
        <div className="flex min-w-0 flex-col items-end gap-1">
          <p className="flex max-w-full items-baseline gap-2">
            <span className="truncate text-xs font-medium text-muted-foreground">
              {mine ? "You" : email}
            </span>
            <MessageTime at={at} />
          </p>
          <div className="flex max-w-full items-center gap-1">
            {aside}
            <div className="min-w-0 rounded-xl rounded-se-sm bg-muted px-3.5 py-2 break-words whitespace-pre-wrap">
              {children}
            </div>
          </div>
        </div>
      </li>
    );
  }
  return (
    <li
      aria-label="Reply from DAWAM"
      aria-busy={busy || undefined}
      className="group/reply flex gap-3"
    >
      <Avatar email={null} />
      <div className="flex min-w-0 flex-1 flex-col gap-2 pt-1">
        {children}
        <div className="flex min-h-7 flex-wrap items-center gap-x-2 gap-y-1">
          {actions}
          <MessageTime at={at} />
          {model && (
            <span
              aria-label="Answered by"
              className={cn(
                "truncate text-xs text-subtle-foreground",
                monoClasses,
              )}
            >
              {fellBack ? `${model} (fallback)` : model}
            </span>
          )}
        </div>
      </div>
    </li>
  );
}

/**
 * Thumbs up/down and an optional comment on an answer. The member rates once and can
 * change the rating or the comment later; the rating is saved on the run.
 */
function AnswerFeedback({
  run,
  workspaceId,
  conversationId,
}: {
  run: Run;
  workspaceId: string;
  conversationId: string;
}) {
  const rate = useRateAnswer(workspaceId, conversationId);
  const saved = run.feedback ?? null;
  const [commenting, setCommenting] = useState(false);
  const [comment, setComment] = useState(saved?.comment ?? "");

  const send = (rating: "up" | "down", text: string) =>
    rate.mutate(
      { runId: run.id, rating, comment: text.trim() || null },
      { onSuccess: () => setCommenting(false) },
    );

  // Laid out in the reply's action row; the comment form and errors wrap below it.
  return (
    <>
      <div
        role="group"
        aria-label="Rate this answer"
        className="-ms-1.5 flex items-center gap-0.5"
      >
        {(["up", "down"] as const).map((rating) => {
          const Icon = rating === "up" ? ThumbsUp : ThumbsDown;
          return (
            <Button
              key={rating}
              variant="ghost"
              size="icon"
              aria-label={rating === "up" ? "Good answer" : "Bad answer"}
              aria-pressed={saved?.rating === rating}
              disabled={rate.isPending}
              className={cn(
                "size-7 text-subtle-foreground [&_svg]:size-3.5",
                saved?.rating === rating && "bg-muted text-foreground",
              )}
              onClick={() => send(rating, saved?.comment ?? "")}
            >
              <Icon aria-hidden />
            </Button>
          );
        })}
        {saved && !commenting && (
          <Button
            variant="ghost"
            size="sm"
            className="text-subtle-foreground"
            onClick={() => {
              setComment(saved.comment ?? "");
              setCommenting(true);
            }}
          >
            {saved.comment ? "Edit comment" : "Add a comment"}
          </Button>
        )}
      </div>
      {saved && commenting && (
        <form
          className="order-last flex basis-full flex-col gap-2 pt-1"
          onSubmit={(event) => {
            event.preventDefault();
            send(saved.rating, comment);
          }}
        >
          <Textarea
            aria-label="Comment on this answer"
            value={comment}
            maxLength={1000}
            rows={2}
            onChange={(event) => setComment(event.target.value)}
          />
          <div className="flex gap-2">
            <Button type="submit" size="sm" disabled={rate.isPending}>
              Save comment
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => setCommenting(false)}
            >
              Cancel
            </Button>
          </div>
        </form>
      )}
      {rate.error instanceof ApiError && (
        <div className="order-last basis-full">
          <ErrorText>{rate.error.message}</ErrorText>
        </div>
      )}
    </>
  );
}

/**
 * A member's message and the assistant's reply to it: the saved reply, or the `live` one
 * while it is written. `onRetry` offers a small Retry beside the message (its answer failed).
 */
function Turn({
  message,
  answer,
  workspaceId,
  conversationId,
  canRate,
  meEmail,
  live = null,
  onRetry,
  aiOff,
}: {
  message: ChatMessage;
  /** The signed-in user's email, so their own messages read "You". */
  meEmail: string | undefined;
  answer: ChatMessage | undefined;
  workspaceId: string;
  conversationId: string;
  canRate: boolean;
  live?: ReactNode;
  onRetry?: () => void;
  aiOff: boolean;
}) {
  const run = message.run;
  return (
    <>
      <Bubble
        email={message.sender?.email ?? "former member"}
        mine={meEmail !== undefined && message.sender?.email === meEmail}
        at={message.created_at}
        aside={
          onRetry && (
            <AiButton
              off={aiOff}
              variant="ghost"
              size="icon"
              aria-label="Retry"
              title="Ask again"
              className="size-7 shrink-0 text-subtle-foreground [&_svg]:size-3.5"
              onClick={onRetry}
            >
              <RotateCcw aria-hidden />
            </AiButton>
          )
        }
      >
        <MessageText
          content={message.content}
          files={message.files ?? []}
          workspaceId={workspaceId}
        />
      </Bubble>
      {live}
      {!live && (answer || hasNotes(run)) && (
        <Bubble
          email={null}
          at={answer?.created_at ?? message.created_at}
          model={answer?.model}
          fellBack={answer?.fell_back ?? false}
          actions={
            answer &&
            run &&
            canRate && (
              <AnswerFeedback
                run={run}
                workspaceId={workspaceId}
                conversationId={conversationId}
              />
            )
          }
        >
          {answer && <Markdown>{answer.content}</Markdown>}
          {run && <RunNotes run={run} workspaceId={workspaceId} />}
        </Bubble>
      )}
    </>
  );
}

/**
 * The model the next message goes to, as a chip in the input's toolbar. `value` may be a
 * model no longer offered; the chip then names `fallback`.
 */
function ModelPicker({
  models,
  value,
  fallback,
  disabled,
  onPick,
}: {
  models: readonly WorkspaceModel[];
  value: string;
  fallback: string;
  disabled: boolean;
  onPick: (id: string) => void;
}) {
  const name = models.find((m) => m.id === value)?.name ?? fallback;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-label={`Model for this message: ${name}`}
          disabled={disabled}
          className="min-w-0 max-w-56 data-[state=open]:bg-muted data-[state=open]:text-foreground"
        >
          <span className="truncate" title={name}>
            {name}
          </span>
          <ChevronDown aria-hidden className="size-3.5" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent side="top" align="start" className="w-80">
        <DropdownMenuLabel>Model for this message</DropdownMenuLabel>
        <DropdownMenuRadioGroup value={value} onValueChange={onPick}>
          {models.map((m) => (
            <DropdownMenuRadioItem key={m.id} value={m.id}>
              <span className="flex min-w-0 flex-1 flex-col">
                <span className="truncate" title={m.name}>
                  {m.name}
                </span>
                <span
                  className="truncate text-xs text-subtle-foreground"
                  title={m.provider_name}
                >
                  {m.provider_name}
                </span>
              </span>
              {m.limited && <Badge>limited</Badge>}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

type Effort = "low" | "medium" | "high";
const EFFORTS: readonly { value: Effort; label: string }[] = [
  { value: "low", label: "Low" },
  { value: "medium", label: "Medium" },
  { value: "high", label: "High" },
];

/** How hard a reasoning model thinks about this message; saved on the conversation. */
function EffortPicker({
  value,
  disabled,
  onPick,
}: {
  value: Effort;
  disabled: boolean;
  onPick: (effort: Effort) => void;
}) {
  const label = EFFORTS.find((e) => e.value === value)?.label ?? "Medium";
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-label={`Effort for this message: ${label}`}
          disabled={disabled}
          className="data-[state=open]:bg-muted data-[state=open]:text-foreground"
        >
          <span>{label}</span>
          <ChevronDown aria-hidden className="size-3.5" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent side="top" align="start" className="w-40">
        <DropdownMenuLabel>Effort for this message</DropdownMenuLabel>
        <DropdownMenuRadioGroup
          value={value}
          onValueChange={(v) => onPick(v as Effort)}
        >
          {EFFORTS.map((e) => (
            <DropdownMenuRadioItem key={e.value} value={e.value}>
              {e.label}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

const conversationClasses =
  "flex w-full items-center gap-1 rounded-md px-2 py-1.5 text-left text-sm text-foreground transition-colors duration-120 hover:bg-muted aria-[current=true]:bg-muted aria-[current=true]:font-semibold disabled:opacity-60";

/**
 * The chat of a Workspace (spec §6.16): the thread with the input pinned at the bottom, and
 * the member's Conversations in a collapsible list on the right (a drawer on narrow
 * screens). The answer streams in and Stop cancels it. Conversations are private unless the
 * member shares them with the Workspace; an archived Workspace's chat is read-only.
 */
export function AssistantPanel({
  workspace,
  context,
  linkedJob = null,
  request = null,
  onClose,
}: {
  workspace: Workspace;
  context: PageContext | null;
  linkedJob?: string | null;
  /** A question to ask on the member's behalf (a page action), once per `nonce`. */
  request?: AssistantRequest | null;
  /** Closes the panel (the overlay below 1024px has no other way out). */
  onClose?: () => void;
}) {
  const me = useMe();
  const conversations = useConversations(workspace.id);
  const create = useCreateConversation(workspace.id);
  const search = useSearchTerm();
  const [chosen, setChosen] = useState<string | null>(null);
  const selected = chosen ?? conversations.data?.[0]?.id ?? null;
  const detail = useConversation(workspace.id, selected);
  const [sent, setSent] = useState<Sent | null>(null);
  // The followed stream's state, under the conversation and run it belongs to.
  const [following, setFollowing] = useState<{ key: string; live: Live } | null>(
    null,
  );
  // Bumped to follow the answer again after its stream dropped before `done`.
  const [reconnects, setReconnects] = useState(0);
  // The drops in a row that brought no event, for the stream they belong to.
  const drops = useRef({ key: "", count: 0 });
  const [question, setQuestion] = useState("");
  // The files picked with `@` for the message being written (their `@path` is in the text),
  // where the caret is, the list's active row, and the `@` whose list was closed with Escape.
  const [mentions, setMentions] = useState<{ id: string; path: string }[]>([]);
  const [caret, setCaret] = useState(0);
  const [activeFile, setActiveFile] = useState(0);
  const [closedAt, setClosedAt] = useState<number | null>(null);
  const caretAfterPick = useRef<number | null>(null);
  const [refusal, setRefusal] = useState<string | null>(null);
  const [listOpen, setListOpen] = useState(isWide);
  const [picked, setPicked] = useState<string | null>(null);
  const [pickedEffort, setPickedEffort] = useState<Effort | null>(null);
  const ai = useWorkspaceAiSettings(workspace.id);
  const aiOff = ai.data?.agent_models.length === 0;
  const send = useSendMessage(workspace.id);
  const retry = useRetryAnswer(workspace.id);
  const streamAnswer = useStreamAnswer(workspace.id);
  const stop = useStopResponse(workspace.id);
  const share = useShareConversation(workspace.id, selected ?? "");
  const remove = useDeleteConversation(workspace.id);
  // The conversation the member asked to delete, while they confirm.
  const [deleting, setDeleting] = useState<{
    id: string;
    title: string;
    answering: boolean;
  } | null>(null);
  const canAsk = allows(workspace, "assistant.ask");
  const archived = workspace.status === "archived";
  const current = conversations.data?.find((c) => c.id === selected);
  // A conversation not in the list yet was just started by this member.
  const mine = current?.mine ?? true;
  // The server decides: the starter, or an Owner or Editor in a shared conversation.
  const canPost = current?.can_post ?? true;
  const messages = detail.data?.messages ?? [];
  // The open conversation's running answer: just sent, or found running when it was opened
  // (a reload, a switch, a second tab). Its stream is followed while it is open.
  const runningRun = [...messages]
    .reverse()
    .find((m) => m.role === "user" && m.run?.status === "running")?.run?.id;
  const mySent = sent !== null && sent.conversationId === selected ? sent : null;
  const streaming = mySent ? mySent.runId : (runningRun ?? null);
  const running = mySent !== null || streaming !== null;
  const streamKey =
    selected !== null && streaming !== null ? `${selected}:${streaming}` : null;
  const live = following?.key === streamKey ? following.live : null;
  // The picker offers the Workspace's agent models and starts on the conversation's last
  // pick, else the Workspace's default agent model.
  const models = ai.data?.agent_models ?? [];
  const fallback = models.find((m) => m.is_default);
  const remembered = models.find((m) => m.id === current?.model_id)?.id;
  const modelId = picked ?? remembered ?? fallback?.id ?? "";
  // The effort picker shows only for a reasoning model; it starts on the conversation's
  // saved effort, else Medium.
  const reasons = models.find((m) => m.id === modelId)?.reasoning ?? false;
  const effort: Effort = pickedEffort ?? current?.effort ?? "medium";
  const input = useRef<HTMLTextAreaElement>(null);
  const thread = useRef<HTMLDivElement>(null);

  // Follow the running answer while its conversation is open; leaving it closes the stream
  // only, never the answer.
  useEffect(() => {
    if (selected === null || streaming === null) {
      return;
    }
    const key = `${selected}:${streaming}`;
    if (drops.current.key !== key) {
      drops.current = { key, count: 0 };
    }
    const controller = new AbortController();
    let retry: ReturnType<typeof setTimeout> | undefined;
    // A stream replays the answer from its start, so its first event starts afresh.
    let fresh = true;
    const dropped = () => {
      if (controller.signal.aborted) {
        return;
      }
      const count = ++drops.current.count;
      if (count >= MAX_DROPS) {
        // Give up: the conversation was fetched again, so it shows what was saved.
        setSent((s) => (s?.runId === streaming ? null : s));
        return;
      }
      const wait = Math.min(RECONNECT_MS * 2 ** (count - 1), MAX_RECONNECT_MS);
      retry = setTimeout(() => setReconnects((n) => n + 1), wait);
    };
    streamAnswer(
      selected,
      (event) => {
        const restart = fresh;
        fresh = false;
        drops.current.count = 0;
        setFollowing((f) => ({
          key,
          live: followed(!restart && f?.key === key ? f.live : LIVE_START, event),
        }));
        // A fallback took over the agent pick: the picker follows it, and the member may
        // switch back. A light model's fallback is never one to pick.
        if (event.type === "done" && event.pickMoved && event.modelId) {
          setPicked(event.modelId);
        }
      },
      controller.signal,
    ).then(
      (over) => {
        if (!over) {
          dropped(); // the connection dropped mid-answer: the answer goes on, follow it again
        } else if (!controller.signal.aborted) {
          setSent((s) => (s?.runId === streaming ? null : s));
        }
      },
      dropped, // closed (aborted), or the network failed
    );
    return () => {
      controller.abort();
      clearTimeout(retry);
    };
  }, [selected, streaming, streamAnswer, reconnects]);

  async function ask(
    conversationId: string,
    content: string,
    asking: PageContext | null = context,
    fileIds: string[] = [],
  ) {
    setRefusal(null);
    const askedAt = new Date().toISOString();
    setSent({ conversationId, question: content, askedAt, runId: null, messageId: null });
    try {
      const started = await send.mutateAsync({
        conversationId,
        content,
        context: asking ?? undefined,
        fileIds,
        modelId: picked ?? undefined,
        effort: reasons ? effort : undefined,
      });
      setSent({
        conversationId,
        question: content,
        askedAt,
        runId: started.run_id,
        messageId: started.message_id,
      });
    } catch (error) {
      setSent(null);
      setRefusal(
        error instanceof ApiError
          ? error.message
          : "The assistant did not answer.",
      );
    }
  }

  /** Ask the member's last message again: its answer failed or was interrupted. */
  function retryLast(conversationId: string, message: ChatMessage) {
    if (aiOff) return;
    setRefusal(null);
    retry.mutate(conversationId, {
      onSuccess: (started) =>
        setSent({
          conversationId,
          question: message.content,
          askedAt: message.created_at,
          runId: started.run_id,
          messageId: started.message_id,
        }),
      onError: (error) =>
        setRefusal(
          error instanceof ApiError ? error.message : "The assistant did not answer.",
        ),
    });
  }

  // As a drawer (narrow screens), the list takes focus when it opens and gives it back to
  // its toggle when it closes.
  const list = useRef<HTMLElement>(null);
  const listToggle = useRef<HTMLButtonElement>(null);
  const focusList = useRef(false);
  useEffect(() => {
    if (listOpen && focusList.current) {
      focusList.current = false;
      list.current
        ?.querySelector<HTMLElement>("button:not(:disabled)")
        ?.focus();
    }
  }, [listOpen]);

  function openList() {
    focusList.current = !isWide();
    setListOpen(true);
  }

  function closeList() {
    setListOpen(false);
    if (!isWide()) {
      listToggle.current?.focus();
    }
  }

  async function submit() {
    const content = question.trim();
    if (aiOff || !canPost || !content || running) {
      return;
    }
    const fileIds = mentions
      .filter((m) => mentionsPath(content, m.path))
      .map((m) => m.id);
    setQuestion("");
    setMentions([]);
    let id = selected;
    if (id === null) {
      const created = await create.mutateAsync();
      id = created.id;
      setChosen(id);
    }
    await ask(id, content, context, fileIds);
  }

  const trigger = canPost && !aiOff && !running ? mentionAt(question, caret) : null;
  const mentionOpen = trigger !== null && trigger.start !== closedAt;
  const found = useSearchWorkspaceFiles(
    workspace.id,
    trigger?.term ?? "",
    mentionOpen,
  );
  const files = mentionOpen ? (found.data ?? []) : [];
  const listId = "assistant-files";
  // The rows that can be picked, and the active one: the chosen row if it can be, else the
  // first that can (-1 when none can).
  const pickable = files.flatMap((f, i) => (unavailable(f) === null ? [i] : []));
  const activeRow = pickable.includes(activeFile)
    ? activeFile
    : (pickable[0] ?? -1);
  const listShown = mentionOpen && files.length > 0;

  function pickFile(file: FoundFile) {
    if (!trigger || unavailable(file) !== null) {
      return;
    }
    const token = `@${file.path} `;
    caretAfterPick.current = trigger.start + token.length;
    setQuestion(
      question.slice(0, trigger.start) + token + question.slice(caret),
    );
    setMentions((all) =>
      all.some((m) => m.id === file.id)
        ? all
        : [...all, { id: file.id, path: file.path }],
    );
  }

  function removeMention(id: string) {
    const gone = mentions.find((m) => m.id === id);
    setMentions((all) => all.filter((m) => m.id !== id));
    if (gone) {
      setQuestion((text) =>
        text.replace(`@${gone.path}`, "").replace("  ", " "),
      );
    }
  }

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void submit();
  }

  function choose(id: string) {
    search.setTyped("");
    setChosen(id);
    setPicked(null);
    setPickedEffort(null);
    setRefusal(null);
    if (!isWide()) {
      closeList();
    }
  }

  // Ask a page action's question once, in the current conversation or a new one.
  const asked = useRef(0);
  useEffect(() => {
    if (
      !request ||
      request.nonce === asked.current ||
      !canAsk ||
      aiOff ||
      archived ||
      running
    ) {
      return;
    }
    asked.current = request.nonce;
    void (async () => {
      let id = selected;
      if (id === null) {
        const created = await create.mutateAsync();
        id = created.id;
        setChosen(id);
      }
      await ask(id, request.prompt, request.context);
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [request]);

  // The input grows with what is typed, up to its maximum height.
  useLayoutEffect(() => {
    const el = input.current;
    if (el) {
      el.style.height = "auto";
      el.style.height = `${el.scrollHeight}px`;
      if (caretAfterPick.current !== null) {
        el.setSelectionRange(caretAfterPick.current, caretAfterPick.current);
        setCaret(caretAfterPick.current);
        caretAfterPick.current = null;
      }
    }
  }, [question]);

  const turns = messages
    .map((message, index) => ({ message, answer: messages[index + 1] }))
    .filter(({ message }) => message.role === "user");

  // Keep the newest message in view.
  useEffect(() => {
    const el = thread.current;
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
  }, [messages.length, live?.text]);

  return (
    <section className="relative flex h-full" aria-labelledby="assistant-title">
      <div className="flex min-w-0 flex-1 flex-col">
        <div className="flex items-center gap-2 px-4 py-2.5">
          <span
            aria-hidden
            className="flex size-6 shrink-0 items-center justify-center rounded-md bg-ai-gradient text-xs text-white"
          >
            ✦
          </span>
          <h3 id="assistant-title" className={h3Classes}>
            Assistant
          </h3>
          {current && (
            <span className="min-w-0 truncate text-sm text-muted-foreground">
              {current.title}
            </span>
          )}
          <span className="ml-auto" />
          {current && mine && !archived && (
            <Popover>
              <PopoverTrigger asChild>
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label={
                    current.shared_with_workspace
                      ? "Sharing: shared with the Workspace"
                      : "Sharing: only you"
                  }
                  className={cn(
                    current.shared_with_workspace && "text-primary",
                  )}
                >
                  <Users aria-hidden />
                </Button>
              </PopoverTrigger>
              <PopoverContent align="end">
                <label className={checkLabelClasses}>
                  <Switch
                    checked={current.shared_with_workspace}
                    disabled={share.isPending}
                    onCheckedChange={(checked) => share.mutate(checked)}
                  />
                  Share with the Workspace&apos;s members
                </label>
              </PopoverContent>
            </Popover>
          )}
          <Button
            ref={listToggle}
            variant="ghost"
            size="icon"
            aria-label={listOpen ? "Hide conversations" : "Show conversations"}
            aria-expanded={listOpen}
            aria-controls="assistant-conversations"
            onClick={() => (listOpen ? closeList() : openList())}
          >
            {listOpen ? (
              <PanelRightClose aria-hidden />
            ) : (
              <PanelRightOpen aria-hidden />
            )}
          </Button>
          {onClose && (
            <Button
              variant="ghost"
              size="icon"
              aria-label="Close Assistant"
              onClick={onClose}
            >
              <X aria-hidden />
            </Button>
          )}
        </div>
        {/* The assistant's signature: a 1px gradient rule under its header. */}
        <div aria-hidden className="h-px shrink-0 bg-ai-gradient" />
        {linkedJob && (
          <div className="max-h-1/2 shrink-0 overflow-y-auto px-4 pt-4">
            <JobProgress key={linkedJob} workspaceId={workspace.id} jobId={linkedJob} />
          </div>
        )}
        <div ref={thread} className="flex-1 overflow-y-auto px-4 py-4">
          <div className="flex min-h-full w-full flex-col gap-4">
          {archived && (
            <Hint>
              This Workspace is archived: conversations are read-only.
            </Hint>
          )}
          {turns.length === 0 && !mySent && canAsk && !archived && (
            <div className="m-auto flex flex-col items-center gap-3 py-8 text-center">
              <span
                aria-hidden
                className="flex size-10 items-center justify-center rounded-xl bg-ai-gradient text-lg text-white"
              >
                ✦
              </span>
              <p className="text-xl font-semibold">How can I help?</p>
              <p className="text-sm text-muted-foreground">
                Ask me anything about {workspace.name} Workspace.
              </p>
            </div>
          )}
          <ol className="flex flex-col gap-6" aria-label="Conversation">
            {turns.map(({ message, answer }, index) => {
              // The reply being written: this message's run is running, or it was just
              // sent or retried.
              const answering =
                message.run?.status === "running" ||
                (streaming !== null &&
                  (live?.messageId ?? mySent?.messageId) === message.id);
              const last = index === turns.length - 1;
              return (
                <Turn
                  key={message.id}
                  message={message}
                  meEmail={me.data?.email}
                  workspaceId={workspace.id}
                  conversationId={selected ?? ""}
                  canRate={!archived}
                  aiOff={aiOff}
                  answer={answer?.role === "assistant" ? answer : undefined}
                  live={
                    answering && (
                      <LiveReply
                        live={live}
                        at={message.created_at}
                        workspaceId={workspace.id}
                      />
                    )
                  }
                  onRetry={
                    last &&
                    !answering &&
                    !running &&
                    canPost &&
                    !archived &&
                    message.run?.status === "failed" &&
                    selected !== null
                      ? () => retryLast(selected, message)
                      : undefined
                  }
                />
              );
            })}
            {mySent &&
              !messages.some((m) => m.id === mySent.messageId) && (
                <>
                  <Bubble
                    email={me.data?.email ?? "you"}
                    mine
                    at={mySent.askedAt}
                  >
                    {mySent.question}
                  </Bubble>
                  <LiveReply
                    live={live}
                    at={mySent.askedAt}
                    workspaceId={workspace.id}
                  />
                </>
              )}
          </ol>
          {refusal && <ErrorText>{refusal}</ErrorText>}
          </div>
        </div>
        {((canAsk && !archived) || aiOff) && (
          <form onSubmit={onSubmit} className="px-4 pt-1 pb-3">
            {/* One box, like a message being written: the text on top, its tools below. */}
            <div className="relative flex w-full flex-col rounded-xl border border-border-strong bg-surface-raised p-1">
              {mentionOpen && (
                <MentionList
                  items={files}
                  searching={found.isPending}
                  active={activeRow}
                  onActive={(i) => pickable.includes(i) && setActiveFile(i)}
                  onPick={pickFile}
                  listId={listId}
                />
              )}
              <PickedFiles files={mentions} onRemove={removeMention} />
              <Textarea
                ref={input}
                aria-label="Ask the assistant"
                role="combobox"
                aria-expanded={listShown}
                aria-controls={listShown ? listId : undefined}
                aria-autocomplete="list"
                aria-activedescendant={
                  listShown && activeRow >= 0
                    ? optionId(listId, activeRow)
                    : undefined
                }
                placeholder={aiOff ? AI_OFF_REASON : "Ask the assistant…"}
                disabled={aiOff || !canPost}
                value={aiOff ? "" : question}
                onChange={(event) => {
                  setQuestion(event.target.value);
                  setCaret(event.target.selectionStart);
                  setActiveFile(0);
                  setClosedAt(null);
                }}
                onSelect={(event) =>
                  setCaret(event.currentTarget.selectionStart)
                }
                onKeyDown={(event) => {
                  if (mentionOpen) {
                    if (
                      (event.key === "ArrowDown" || event.key === "ArrowUp") &&
                      pickable.length > 0
                    ) {
                      // Arrows skip the rows that cannot be picked.
                      event.preventDefault();
                      const at = pickable.indexOf(activeRow);
                      const step = event.key === "ArrowDown" ? 1 : -1;
                      const next =
                        (at + step + pickable.length) % pickable.length;
                      setActiveFile(pickable[next] ?? 0);
                      return;
                    }
                    if (event.key === "Escape") {
                      // Closes the list, not the whole Assistant.
                      event.preventDefault();
                      event.stopPropagation();
                      setClosedAt(trigger.start);
                      return;
                    }
                    const row = files[activeRow];
                    // With nothing to pick, Enter sends as usual.
                    if (
                      (event.key === "Enter" || event.key === "Tab") &&
                      !event.nativeEvent.isComposing &&
                      row
                    ) {
                      event.preventDefault();
                      pickFile(row);
                      return;
                    }
                  }
                  // keyCode 229: Safari's IME composition, which isComposing misses.
                  if (
                    event.key === "Enter" &&
                    !event.shiftKey &&
                    !event.nativeEvent.isComposing &&
                    event.keyCode !== 229
                  ) {
                    event.preventDefault();
                    void submit();
                  }
                }}
                rows={1}
                maxLength={8000}
                className="max-h-48 min-h-11 resize-none rounded-lg border-0 bg-transparent px-2.5 pt-2 pb-1"
              />
              <div className="flex items-center gap-1 px-1 pt-1">
                {models.length > 0 && (
                  <ModelPicker
                    models={models}
                    value={modelId}
                    fallback={fallback?.name ?? "Default"}
                    disabled={!canPost || running}
                    onPick={setPicked}
                  />
                )}
                {reasons && (
                  <EffortPicker
                    value={effort}
                    disabled={!canPost || running}
                    onPick={setPickedEffort}
                  />
                )}
                <span className="ms-auto" />
                {running ? (
                  <AiButton
                    off={aiOff}
                    type="button"
                    size="icon"
                    aria-label="Stop"
                    className="rounded-lg"
                    onClick={() => selected && stop.mutate(selected)}
                  >
                    <Square aria-hidden className="fill-current" />
                  </AiButton>
                ) : (
                  <AiButton
                    off={aiOff}
                    type="submit"
                    variant="primary"
                    size="icon"
                    aria-label="Send"
                    className="rounded-lg"
                    disabled={!canPost || question.trim() === ""}
                  >
                    <ArrowUp aria-hidden />
                  </AiButton>
                )}
              </div>
            </div>
            {/* The keys hint shows only while the input is empty; it keeps its line so
                the box does not jump while typing. */}
            {!aiOff && <p
              className={cn(
                "mt-1.5 text-center text-xs text-subtle-foreground",
                canPost && question !== "" && "invisible",
              )}
            >
              {canPost
                ? "Enter to send, Shift+Enter for a new line."
                : "Viewers can only read this shared conversation."}
            </p>}
          </form>
        )}
      </div>
      {listOpen && (
        <>
          {/* Below 1024px the list is a drawer over the chat; clicking beside it closes it. */}
          <div
            aria-hidden
            className="absolute inset-0 z-10 bg-overlay lg:hidden"
            onClick={closeList}
          />
          <nav
            ref={list}
            id="assistant-conversations"
            aria-label="Conversations"
            onKeyDown={(event) => {
              // As a drawer, Escape closes only the drawer, not the whole Assistant.
              if (event.key === "Escape" && !isWide()) {
                event.stopPropagation();
                closeList();
              }
            }}
            className="absolute inset-y-0 right-0 z-20 flex w-60 max-w-[85%] flex-col border-l border-border bg-surface shadow-lg lg:static lg:z-auto lg:w-56 lg:shadow-none"
          >
            {canAsk && !archived && (
              <div className="p-3 [&>span]:w-full">
                <AiButton
                  off={aiOff}
                  type="button"
                  className="w-full"
                  disabled={create.isPending}
                  onClick={async () => {
                    const created = await create.mutateAsync();
                    choose(created.id);
                  }}
                >
                  <Plus aria-hidden />
                  New conversation
                </AiButton>
              </div>
            )}
            <ConversationSearchBox
              value={search.typed}
              onChange={search.setTyped}
            />
            {search.term !== "" && (
              <ConversationSearchResults
                workspaceId={workspace.id}
                term={search.term}
                onOpen={choose}
              />
            )}
            {search.term === "" && conversations.isError && (
              <div className="px-3">
                <ErrorText>Could not load the conversations.</ErrorText>
              </div>
            )}
            {search.term === "" &&
              conversations.isSuccess &&
              conversations.data.length === 0 && (
                <Hint className="px-3">No conversations yet.</Hint>
              )}
            {/* Room around the items so their focus ring is not cut off by the scroll box. */}
            {search.term === "" && (
              <ul className="flex flex-1 flex-col gap-1 overflow-y-auto px-2 pt-1 pb-3">
                {conversations.data?.map((c) => {
                  const answering =
                    c.activity === "answering" || (c.id === selected && running);
                  return (
                    <li key={c.id} className="group/row relative">
                      <button
                        type="button"
                        className={cn(
                          conversationClasses,
                          c.mine && canAsk && !archived && "pe-8",
                        )}
                        aria-current={c.id === selected ? "true" : undefined}
                        onClick={() => choose(c.id)}
                      >
                        <span className="flex min-w-0 flex-1 flex-col">
                          <span className="flex min-w-0 items-center gap-1.5">
                            {answering && (
                              <span
                                aria-hidden
                                className="size-1.5 shrink-0 rounded-full bg-ai-gradient"
                              />
                            )}
                            <span className="min-w-0 truncate">{c.title}</span>
                            {!c.mine && (
                              <span className="shrink-0 text-xs text-subtle-foreground">
                                (shared)
                              </span>
                            )}
                          </span>
                          {answering ? (
                            <span className="ai-shimmer w-fit text-xs font-normal">
                              answering…
                            </span>
                          ) : (
                            c.activity === "needs_reply" && (
                              <span className="flex items-center gap-1 text-xs font-normal text-muted-foreground">
                                <MessageCircleQuestion
                                  aria-hidden
                                  className="size-3 shrink-0"
                                />
                                needs your reply
                              </span>
                            )
                          )}
                        </span>
                      </button>
                      {/* Only who started a conversation may delete it. */}
                      {c.mine && canAsk && !archived && (
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon"
                          aria-label={`Delete ${c.title}`}
                          className="absolute inset-y-0 end-1 my-auto size-6 opacity-0 group-hover/row:opacity-100 focus-visible:opacity-100 pointer-coarse:opacity-100 hover:text-danger-strong [&_svg]:size-3.5"
                          onClick={() =>
                            setDeleting({ id: c.id, title: c.title, answering })
                          }
                        >
                          <Trash2 aria-hidden />
                        </Button>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </nav>
        </>
      )}
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(open) => {
          if (!open) {
            setDeleting(null);
            remove.reset();
          }
        }}
        title="Delete conversation"
        description={
          <>
            Delete <strong className="font-medium">{deleting?.title}</strong>?
            It is removed for you and for every member it is shared with.
            {deleting?.answering && " It's still answering; deleting stops it."}
          </>
        }
        confirmLabel="Delete conversation"
        pending={remove.isPending}
        error={remove.error}
        onConfirm={() => {
          if (!deleting) {
            return;
          }
          const id = deleting.id;
          remove.mutate(id, {
            onSuccess: () => {
              setSent((s) => (s?.conversationId === id ? null : s));
              if (id === selected) {
                setChosen(null);
                setPicked(null);
                setPickedEffort(null);
              }
              setDeleting(null);
            },
          });
        }}
      />
    </section>
  );
}
