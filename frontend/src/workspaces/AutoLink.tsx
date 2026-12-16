// Auto-link (spec §6.13): the split button that starts the AI job for a scope of KPIs or for
// one KPI, its status bar, and the Link suggestions the job leaves for a user to accept, edit
// or reject: links with their Formula SQL. Nothing changes until a suggestion is accepted.
import {
  ChevronDown,
  ChevronRight,
  Loader2,
  Trash2,
  Wand,
  X,
} from "lucide-react";
import { Fragment, useState } from "react";

import { ApiError } from "../api/client";
import { AI_OFF_REASON, AiOffTooltip, useWorkspaceAiOff } from "./WorkspaceAiControls";
import type { Kpi } from "../api/kpis";
import {
  isAutoLinkRunning,
  useAcceptAllLinkSuggestions,
  useAcceptLinkSuggestion,
  useAutoLinkJob,
  useAutoLinkSkipped,
  useDismissAutoLinkSkipped,
  useLinkSuggestions,
  useRejectLinkSuggestion,
  useStartAutoLink,
  type AutoLinkJob,
  type AutoLinkScope,
  type AutoLinkTarget,
  type LinkSuggestion,
} from "../api/kpiAutoLink";
import type { SourceSystem } from "../api/systems";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "../components/ui/dropdown-menu";
import { toast } from "../components/ui/sonner";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "../components/ui/table";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "../components/ui/tooltip";
import { cn } from "../lib/utils";
import {
  NO_MODEL_TIP,
  REASON_LABELS,
  ReasonBadge,
  ReasonText,
} from "./KpiLinksPanel";
import { Message, StatusBar } from "./KpiSuggestJob";
import { EmptyState, TableCard, linkButtonClasses, monoClasses } from "./parts";
import { SkippedSection } from "./SuggestedParts";

export const AUTO_LINK_TIP =
  "Starts an AI job that reads the KPI, its links and Formula SQL, and the model, and suggests links and SQL. Nothing changes until you accept.";
const AUTO_LINK_ALL_TIP =
  "Auto-link all KPIs. Nothing changes until you accept.";
/** Row 15 of the Auto-link case table: new links without SQL while the KPI's own SQL reads the old columns. */
export const SQL_FIX_TEXT =
  "Your current Formula SQL reads the old columns; update it after accepting. Accept opens the editor.";
export const BUSY_TIP = "Another Auto-link job is running. One runs at a time.";
/** Why an out of date suggestion can only be rejected. */
export const outOfDateText = (suggestion: LinkSuggestion) =>
  `${suggestion.out_of_date ?? ""} Reject it, or run Auto-link again.`;

const plural = (n: number, one: string, many: string) =>
  `${n} ${n === 1 ? one : many}`;

/** What every Auto-link button needs: the running job, the waiting suggestions and the start. */
export type AutoLink = {
  job: AutoLinkJob | null;
  running: boolean;
  suggestions: readonly LinkSuggestion[];
  waiting: ReadonlyMap<string, LinkSuggestion>;
  /** Core and Mart have no tables yet: nothing can be linked. */
  noModel: boolean;
  aiOff: boolean;
  starting: boolean;
  start: (target: AutoLinkTarget) => void;
};

/** Owners and editors only (`enabled`): the job, the waiting suggestions and the start. */
export function useAutoLink(
  workspaceId: string,
  enabled: boolean,
  noModel: boolean,
): AutoLink {
  const job = useAutoLinkJob(workspaceId, enabled);
  const suggestions = useLinkSuggestions(workspaceId, enabled);
  const start = useStartAutoLink(workspaceId);
  const aiOff = useWorkspaceAiOff(workspaceId);
  const list = suggestions.data ?? [];
  return {
    job: job.data ?? null,
    running: isAutoLinkRunning(job.data),
    suggestions: list,
    waiting: new Map(list.map((s) => [s.kpi_id, s])),
    noModel,
    aiOff,
    starting: start.isPending,
    start: (target) =>
      start.mutate(target, {
        onError: (error) =>
          toast.error(
            error instanceof ApiError && error.code === "kpi_auto_link_running"
              ? BUSY_TIP
              : `Could not start: ${error.message}`,
          ),
      }),
  };
}

/** The KPIs each scope reads, as the server picks them. */
function inScope(kpi: Kpi, scope: AutoLinkScope): boolean {
  switch (scope) {
    case "unlinked":
      return kpi.link_count === 0 && !kpi.not_computable;
    case "without_sql":
      return kpi.link_count > 0 && !kpi.formula_sql;
    default:
      return true;
  }
}

const SCOPES: readonly { scope: AutoLinkScope; label: string; help: string }[] =
  [
    {
      scope: "all",
      label: "All KPIs",
      help: "Re-checks every KPI: links, marks and Formula SQL. Slowest.",
    },
    {
      scope: "unlinked",
      label: "Unlinked KPIs",
      help: "KPIs with no links and no can\u2019t-compute mark.",
    },
    {
      scope: "without_sql",
      label: "KPIs without SQL",
      help: "Drafts Formula SQL for linked KPIs. May also suggest new links.",
    },
  ];

/**
 * Auto-link KPIs, a split button: the main part runs All KPIs, the arrow opens the scopes with
 * how many KPIs each reads. Disabled while any job runs and before Core or Mart has tables.
 */
export function AutoLinkKpisButton({
  auto,
  kpis,
}: {
  auto: AutoLink;
  /** Every KPI of the Workspace's KPIs tab, to count each scope (the job reads them all);
   * `null` on a page that lists only some of them, which shows no counts. */
  kpis: readonly Kpi[] | null;
}) {
  const mine = auto.running && auto.job?.scope !== "kpi";
  const tip = auto.aiOff ? AI_OFF_REASON : auto.noModel
    ? NO_MODEL_TIP
    : auto.running
      ? mine
        ? "Auto-linking now"
        : BUSY_TIP
      : AUTO_LINK_ALL_TIP;
  const disabled = auto.aiOff || auto.noModel || auto.running || auto.starting;
  return (
    <span className="inline-flex">
      <Tooltip>
        <TooltipTrigger asChild>
          <span tabIndex={0} className="inline-flex rounded-md focus-visible:ring-2 focus-visible:ring-primary">
            <Button
              type="button"
              className="rounded-r-none"
              disabled={disabled}
              onClick={() => auto.start({ scope: "all" })}
            >
              <Wand aria-hidden />
              {mine ? "Auto-linking…" : "Auto-link KPIs"}
            </Button>
          </span>
        </TooltipTrigger>
        <TooltipContent>{tip}</TooltipContent>
      </Tooltip>
      {auto.aiOff ? (
        <AiOffTooltip off>
          <Button type="button" className="rounded-l-none border-l-0 px-2" aria-label="Auto-link options" disabled>
            <ChevronDown aria-hidden />
          </Button>
        </AiOffTooltip>
      ) : <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            type="button"
            className="rounded-l-none border-l-0 px-2"
            aria-label="Auto-link options"
            disabled={disabled}
          >
            <ChevronDown aria-hidden />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-80">
          {SCOPES.map(({ scope, label, help }) => (
            <DropdownMenuItem
              key={scope}
              className="flex-col items-start gap-0.5"
              onSelect={() => auto.start({ scope })}
            >
              <span className="flex w-full justify-between gap-2">
                <span className="font-medium">{label}</span>
                {kpis && (
                  <span className="text-subtle-foreground tabular-nums">
                    {kpis.filter((k) => inScope(k, scope)).length}
                  </span>
                )}
              </span>
              <span className="text-xs text-muted-foreground">{help}</span>
            </DropdownMenuItem>
          ))}
        </DropdownMenuContent>
      </DropdownMenu>}
    </span>
  );
}

/**
 * Auto-link on one KPI. While any job runs every button is disabled; the one being linked
 * reads "Auto-linking…". A KPI with a current suggestion waiting shows "Suggestion waiting"
 * instead, which opens the Link suggestions tab. Clicks do not reach the table row around it.
 */
export function AutoLinkButton({
  auto,
  kpiId,
  label = "Auto-link",
  size,
  onOpenSuggestions,
}: {
  auto: AutoLink;
  kpiId: string;
  label?: string;
  size?: "sm" | "default";
  onOpenSuggestions: () => void;
}) {
  // A stale suggestion can only be rejected, so its KPI can start Auto-link again.
  if (auto.waiting.get(kpiId)?.stale === false) {
    return (
      <Button
        type="button"
        size={size}
        onClick={(event) => {
          event.stopPropagation();
          onOpenSuggestions();
        }}
      >
        Suggestion waiting
      </Button>
    );
  }
  const mine = auto.running && auto.job?.kpi_id === kpiId;
  const tip = auto.aiOff ? AI_OFF_REASON : auto.noModel
    ? NO_MODEL_TIP
    : auto.running
      ? mine
        ? "Auto-linking now"
        : BUSY_TIP
      : AUTO_LINK_TIP;
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span tabIndex={0} className="inline-flex rounded-md focus-visible:ring-2 focus-visible:ring-primary">
          <Button
            type="button"
            size={size}
            disabled={auto.aiOff || auto.noModel || auto.running || auto.starting}
            onClick={(event) => {
              event.stopPropagation();
              auto.start({ kpiId });
            }}
          >
            <Wand aria-hidden />
            {mine ? "Auto-linking…" : label}
          </Button>
        </span>
      </TooltipTrigger>
      <TooltipContent>{tip}</TooltipContent>
    </Tooltip>
  );
}

// An ended job's outcome shows until it is dismissed, also on a later visit to the page.
const seenKey = (jobId: string) => `dawam:kpi-auto-link-seen:${jobId}`;

function wasSeen(jobId: string): boolean {
  try {
    return window.localStorage.getItem(seenKey(jobId)) !== null;
  } catch {
    return false;
  }
}

function markSeen(jobId: string): void {
  try {
    window.localStorage.setItem(seenKey(jobId), "1");
  } catch {
    // Without storage the outcome only hides until the page is opened again.
  }
}

/**
 * Under the page header while the job runs and once it ends, until dismissed: how many KPIs
 * can be linked and how many can't be computed, with a link to the Link suggestions tab.
 * `kpis` are the KPIs of the KPIs tab (to name the one being linked and count the KPIs a run
 * reads).
 */
export function AutoLinkStatusBar({
  auto,
  kpis,
  wholeWorkspace = true,
  onOpenSuggestions,
}: {
  auto: AutoLink;
  kpis: readonly Kpi[];
  /** `kpis` are every KPI of the Workspace; otherwise a run's title names no number. */
  wholeWorkspace?: boolean;
  onOpenSuggestions: () => void;
}) {
  const [dismissed, setDismissed] = useState<string | null>(null);
  const job = auto.job;
  if (job === null) {
    return null;
  }
  const name = kpis.find((k) => k.id === job.kpi_id)?.name ?? "this KPI";
  if (auto.running) {
    const reads =
      job.scope === "kpi"
        ? 1
        : kpis.filter((k) => inScope(k, job.scope as AutoLinkScope)).length;
    const title = (
      wholeWorkspace
        ? {
            all: `Auto-linking all ${plural(reads, "KPI", "KPIs")}…`,
            unlinked: `Auto-linking ${reads} unlinked ${reads === 1 ? "KPI" : "KPIs"}…`,
            without_sql: `Drafting Formula SQL for ${plural(reads, "KPI", "KPIs")} without SQL…`,
            kpi: `Auto-linking ${name}…`,
          }
        : {
            all: "Auto-linking all KPIs…",
            unlinked: "Auto-linking unlinked KPIs…",
            without_sql: "Drafting Formula SQL for KPIs without SQL…",
            kpi: `Auto-linking ${name}…`,
          }
    )[job.scope];
    return (
      <StatusBar tone="running">
        <Loader2
          aria-hidden
          className="mt-0.5 size-4 shrink-0 text-info motion-safe:animate-spin"
        />
        <Message title={title}>
          The AI reads each KPI, its current links and Formula SQL, and the
          model. You can leave this page.
        </Message>
      </StatusBar>
    );
  }
  if (wasSeen(job.job_id) || dismissed === job.job_id) {
    return null;
  }
  const dismiss = (
    <Button
      type="button"
      variant="ghost"
      size="icon"
      className="ml-auto shrink-0"
      aria-label="Dismiss"
      onClick={() => {
        markSeen(job.job_id);
        setDismissed(job.job_id);
      }}
    >
      <X aria-hidden />
    </Button>
  );
  if (job.status !== "succeeded") {
    return (
      <StatusBar tone="failed">
        <Message title="Auto-link failed">
          {job.error || "The job ended before it finished."}
        </Message>
        {dismiss}
      </StatusBar>
    );
  }
  const linked = job.linked ?? 0;
  const cannot = job.cannot_compute ?? 0;
  const skipped = job.skipped ?? 0;
  const unchanged = job.unchanged ?? 0;
  const mine = auto.waiting.get(job.kpi_id ?? "");
  const reasonLabel = mine?.cannot_compute_reason
    ? REASON_LABELS[mine.cannot_compute_reason].toLowerCase()
    : "not in sources";
  const summary =
    job.scope === "kpi"
      ? linked > 0
        ? `${name}: links suggested`
        : cannot > 0
          ? `${name}: can't be computed from the model (${reasonLabel})`
          : skipped > 0
            ? `${name}: skipped`
            : unchanged > 0
              ? `${name}: already fits`
              : `${name}: no valid links to suggest`
      : `Auto-link (${SCOPE_NAMES[job.scope]}): ${linked} to review, ${cannot} can't be computed, ${skipped} skipped`;
  const notes = [
    unchanged > 0 &&
      `${plural(unchanged, "KPI already fits", "KPIs already fit")}: their links and Formula SQL stay.`,
    skipped > 0 && "Skipped in Link suggestions lists why.",
  ].filter(Boolean);
  return (
    <StatusBar tone="done">
      <Message title={`${summary}. Nothing changes until you accept.`}>
        {notes.length > 0 && notes.join(" ")}
      </Message>
      <Button
        type="button"
        variant="ghost"
        size="sm"
        className={cn(linkButtonClasses, "ml-auto self-center")}
        onClick={onOpenSuggestions}
      >
        Open Link suggestions
      </Button>
      {dismiss}
    </StatusBar>
  );
}

const SCOPE_NAMES: Record<AutoLinkJob["scope"], string> = {
  all: "all KPIs",
  unlinked: "unlinked KPIs",
  without_sql: "KPIs without SQL",
  kpi: "one KPI",
};

const columnLabel = (link: LinkSuggestion["columns"][number]) =>
  `${link.layer}.${link.table_name}.${link.column_name}`;

/** What a suggestion changes, as its badge reads. */
function changeOf(s: LinkSuggestion): string {
  if (s.columns.length === 0) {
    return "Can't compute";
  }
  if (s.current_columns.length > 0) {
    const now = new Set(s.current_columns.map((c) => c.dw_column_id));
    const same =
      now.size === s.columns.length &&
      s.columns.every((c) => now.has(c.dw_column_id));
    if (same) {
      return "Change SQL";
    }
    return s.formula_sql ? "Change links + SQL" : "Change links";
  }
  return s.formula_sql ? "New links + SQL" : "New links";
}

/** The suggestion's change as a badge: New links + SQL, Change SQL, Can't compute, … */
export function ChangeBadge({ suggestion }: { suggestion: LinkSuggestion }) {
  const change = changeOf(suggestion);
  return (
    <Badge variant={change === "Can't compute" ? "warning" : "accent"}>
      {change}
    </Badge>
  );
}

type DiffLine = { sign: "+" | "-" | " "; text: string };

/** The links diff: removed columns first (−, struck through), then the suggested ones, added
 * (+) or kept. */
function linkDiff(s: LinkSuggestion): DiffLine[] {
  const now = new Set(s.columns.map((c) => c.dw_column_id));
  const was = new Set(s.current_columns.map((c) => c.dw_column_id));
  return [
    ...s.current_columns
      .filter((c) => !now.has(c.dw_column_id))
      .map((c) => ({ sign: "-" as const, text: columnLabel(c) })),
    ...s.columns.map((c) => ({
      sign: was.has(c.dw_column_id) ? (" " as const) : ("+" as const),
      text: columnLabel(c),
    })),
  ];
}

function linkSummary(s: LinkSuggestion): string {
  if (s.columns.length === 0) {
    return "—";
  }
  const lines = linkDiff(s);
  const added = lines.filter((l) => l.sign === "+").length;
  const removed = lines.filter((l) => l.sign === "-").length;
  if (added === 0 && removed === 0) {
    return "No change";
  }
  return `${[added && `+${added}`, removed && `\u2212${removed}`].filter(Boolean).join("  ")} columns`;
}

/** The Formula SQL column: New, Changed or Not drafted (the KPI ends up without fitting SQL). */
function SqlSummary({ suggestion: s }: { suggestion: LinkSuggestion }) {
  if (s.columns.length === 0) {
    return <span className="text-subtle-foreground">—</span>;
  }
  if (s.formula_sql) {
    return (
      <Badge variant="accent">
        {s.current_formula_sql ? "Changed" : "New"}
      </Badge>
    );
  }
  if (s.sql_fix_needed || !s.current_formula_sql) {
    return <Badge variant="warning">Not drafted</Badge>;
  }
  return <span className="text-subtle-foreground">—</span>;
}

const LINE_TONES: Record<DiffLine["sign"], string> = {
  "+": "bg-success-subtle text-success-strong",
  "-": "bg-danger-subtle text-danger-strong",
  " ": "text-foreground",
};

function DiffLines({
  lines,
  strike = false,
  label,
}: {
  lines: readonly DiffLine[];
  /** Removed lines are struck through (links; the SQL is not). */
  strike?: boolean;
  label: string;
}) {
  return (
    <div
      aria-label={label}
      className="overflow-x-auto rounded-md border border-border bg-surface-raised"
    >
      {lines.map((line, i) => (
        <div
          key={i}
          className={cn(
            monoClasses,
            "px-2.5 text-xs leading-5 whitespace-pre",
            LINE_TONES[line.sign],
            strike && line.sign === "-" && "line-through",
          )}
        >
          <span aria-hidden className="inline-block w-3.5">
            {line.sign === "-" ? "\u2212" : line.sign}
          </span>
          {line.text}
        </div>
      ))}
    </div>
  );
}

const sqlLines = (sql: string | null, sign: DiffLine["sign"]): DiffLine[] =>
  sql ? sql.split("\n").map((text) => ({ sign, text })) : [];

/**
 * A suggestion's details: the links diff (or why the model can't compute the KPI) and the
 * Formula SQL, the whole current SQL in red, then the whole proposed SQL in green (no line
 * matching), with the SQL-fix warning and notes under it. `stacked` puts the SQL under the
 * links (the side panel).
 */
export function SuggestionDetails({
  suggestion: s,
  stacked = false,
}: {
  suggestion: LinkSuggestion;
  stacked?: boolean;
}) {
  const proposed = Boolean(s.formula_sql);
  const sql: DiffLine[] =
    proposed || s.sql_fix_needed
      ? [
          ...sqlLines(s.current_formula_sql, "-"),
          ...sqlLines(s.formula_sql, "+"),
        ]
      : sqlLines(s.current_formula_sql, " ");
  const notes = [
    s.columns.length > 0 &&
      !proposed &&
      !s.sql_fix_needed &&
      !s.current_formula_sql &&
      "No Formula SQL proposed. If the draft failed the checks, Skipped lists why.",
    s.out_of_date && outOfDateText(s),
  ].filter(Boolean);
  return (
    <div className={cn("grid gap-4", !stacked && "grid-cols-5")}>
      <div className={cn("min-w-0", !stacked && "col-span-2")}>
        <div className="mb-1 text-xs font-medium text-subtle-foreground">
          Links
        </div>
        {s.columns.length === 0 ? (
          <span className="flex flex-col items-start gap-1 text-sm text-muted-foreground">
            <ReasonBadge reason={s.cannot_compute_reason} />
            <span>
              <ReasonText
                reason={s.cannot_compute_reason}
                tables={s.staging_tables}
                note={s.cannot_compute_note}
              />
            </span>
          </span>
        ) : (
          <DiffLines lines={linkDiff(s)} strike label="Links diff" />
        )}
      </div>
      {s.columns.length > 0 && (
        <div className={cn("min-w-0", !stacked && "col-span-3")}>
          <div className="mb-1 text-xs font-medium text-subtle-foreground">
            Formula SQL
          </div>
          {sql.length > 0 && <DiffLines lines={sql} label="Formula SQL diff" />}
          {s.sql_fix_needed && (
            <p className="m-0 mt-2 rounded-md bg-warning-subtle px-2.5 py-1.5 text-xs text-warning-strong">
              {SQL_FIX_TEXT}
            </p>
          )}
          {notes.map((note) => (
            <p
              key={String(note)}
              className="m-0 mt-1.5 text-xs text-subtle-foreground"
            >
              {note}
            </p>
          ))}
        </div>
      )}
      {s.columns.length === 0 && s.out_of_date && (
        <p className="m-0 text-xs text-subtle-foreground">{outOfDateText(s)}</p>
      )}
    </div>
  );
}

/** What a suggestion changes: its badge, then the details (side panel). */
export function SuggestionText({ suggestion }: { suggestion: LinkSuggestion }) {
  return (
    <div className="flex flex-col items-start gap-2">
      <ChangeBadge suggestion={suggestion} />
      <SuggestionDetails suggestion={suggestion} stacked />
    </div>
  );
}

/**
 * Accept, Edit and Reject for one suggestion (an out of date one only Reject). Given
 * `onDelete`, a KPI the model can't compute also offers to delete it.
 */
export function SuggestionActions({
  workspaceId,
  suggestion,
  onEdit,
  onDelete,
}: {
  workspaceId: string;
  suggestion: LinkSuggestion;
  onEdit: () => void;
  onDelete?: () => void;
}) {
  const accept = useAcceptLinkSuggestion(workspaceId);
  const reject = useRejectLinkSuggestion(workspaceId);
  const busy = accept.isPending || reject.isPending;
  const stale = Boolean(suggestion.out_of_date);
  return (
    <span
      className="inline-flex gap-1.5"
      onClick={(event) => event.stopPropagation()}
    >
      {!stale && (
        <>
          <Button
            type="button"
            size="sm"
            variant="secondary"
            disabled={busy}
            onClick={() =>
              // Row 15: the KPI's SQL reads the old columns, so Accept opens the editor.
              suggestion.sql_fix_needed
                ? onEdit()
                : accept.mutate(suggestion, {
                    onSuccess: () =>
                      toast.success(
                        suggestion.columns.length > 0
                          ? `${suggestion.kpi_name}: links and Formula SQL saved.`
                          : `${suggestion.kpi_name}: suggestion accepted.`,
                      ),
                    onError: (error) =>
                      toast.error(
                        error instanceof ApiError &&
                          error.code === "version_conflict"
                          ? "This KPI changed since the suggestion was made. Reload and try again."
                          : error.message,
                      ),
                  })
            }
          >
            Accept
          </Button>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            disabled={busy}
            onClick={onEdit}
          >
            Edit
          </Button>
        </>
      )}
      <Button
        type="button"
        size="sm"
        variant={stale ? "secondary" : "ghost"}
        disabled={busy}
        onClick={() =>
          reject.mutate(suggestion.kpi_id, {
            onSuccess: () =>
              toast.success(`${suggestion.kpi_name}: suggestion rejected.`),
            onError: (error) => toast.error(error.message),
          })
        }
      >
        Reject
      </Button>
      {onDelete && suggestion.columns.length === 0 && (
        <Button
          type="button"
          size="icon"
          variant="ghost"
          aria-label={`Delete ${suggestion.kpi_name}`}
          title="Delete KPI"
          disabled={busy}
          className="hover:text-danger-strong"
          onClick={onDelete}
        >
          <Trash2 aria-hidden />
        </Button>
      )}
    </span>
  );
}

/** At the top of a KPI's side panel while a suggestion waits for it. */
export function SuggestionBlock({
  workspaceId,
  suggestion,
  onEdit,
}: {
  workspaceId: string;
  suggestion: LinkSuggestion;
  onEdit: () => void;
}) {
  return (
    <div
      aria-label="Auto-link suggests"
      className="flex flex-col gap-2 rounded-lg border border-border bg-surface px-3 py-2.5 text-sm"
    >
      <span className="text-xs font-medium text-foreground">
        Auto-link suggests
      </span>
      <SuggestionText suggestion={suggestion} />
      <SuggestionActions
        workspaceId={workspaceId}
        suggestion={suggestion}
        onEdit={onEdit}
      />
    </div>
  );
}

/** The Link suggestions tab: the waiting suggestions, with Accept all. */
export function LinkSuggestionsTab({
  workspaceId,
  systemId = null,
  suggestions,
  systems,
  canEdit,
  onEdit,
  onDelete,
}: {
  workspaceId: string;
  /** On a Source System's KPIs page: Accept all accepts only that system's suggestions. */
  systemId?: string | null;
  /** The member edits KPIs: only then is the Skipped list read and shown. */
  canEdit: boolean;
  suggestions: readonly LinkSuggestion[];
  systems: readonly SourceSystem[];
  onEdit: (kpiId: string) => void;
  /** Delete a KPI the model can't compute (opens the delete confirmation). */
  onDelete?: (kpiId: string) => void;
}) {
  const acceptAll = useAcceptAllLinkSuggestions(workspaceId);
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set());
  const job = useAutoLinkJob(workspaceId, canEdit).data ?? null;
  const skipped = canEdit && (
    <AutoLinkSkipped
      workspaceId={workspaceId}
      run={job ? `${job.job_id}:${job.finished_at ?? ""}` : null}
    />
  );
  if (suggestions.length === 0) {
    return (
      <>
        {skipped}
        <EmptyState title="No link suggestions">
          Start Auto-link KPIs to have the AI suggest links and Formula SQL for
          your KPIs.
        </EmptyState>
      </>
    );
  }
  const toggle = (kpiId: string) => {
    const next = new Set(open);
    if (!next.delete(kpiId)) {
      next.add(kpiId);
    }
    setOpen(next);
  };
  return (
    <>
      {skipped}
      <div className="flex flex-wrap items-center gap-3">
        <p className="m-0 min-w-0 flex-1 text-sm text-muted-foreground">
          {plural(suggestions.length, "suggestion", "suggestions")} from
          Auto-link. Accepting saves the links and the Formula SQL together, or
          marks the KPI as not computable yet.
        </p>
        <Button
          type="button"
          variant="primary"
          disabled={acceptAll.isPending}
          onClick={() =>
            acceptAll.mutate(systemId, {
              onSuccess: (done) =>
                toast.success(
                  `${plural(done.accepted, "suggestion", "suggestions")} accepted.` +
                    (done.needs_sql_fix > 0
                      ? ` ${plural(done.needs_sql_fix, "needs", "need")} an SQL fix and ${done.needs_sql_fix === 1 ? "stays" : "stay"}.`
                      : "") +
                    (done.skipped > 0
                      ? ` ${done.skipped} could not be accepted and stay.`
                      : ""),
                ),
              onError: (error) => toast.error(error.message),
            })
          }
        >
          Accept all
        </Button>
      </div>
      <TableCard>
        <Table aria-label="Link suggestions list">
          <TableHeader>
            <TableRow>
              <TableHead className="w-10">
                <span className="sr-only">Details</span>
              </TableHead>
              <TableHead>KPI</TableHead>
              <TableHead>Change</TableHead>
              <TableHead>Links</TableHead>
              <TableHead>Formula SQL</TableHead>
              <TableHead>
                <span className="sr-only">Actions</span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {suggestions.map((s) => {
              const expanded = open.has(s.kpi_id);
              return (
                <Fragment key={s.kpi_id}>
                  <TableRow className={cn(expanded && "bg-surface")}>
                    <TableCell className="w-10 pe-1">
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        className="px-1.5"
                        aria-label={`Show details of ${s.kpi_name}`}
                        aria-expanded={expanded}
                        onClick={() => toggle(s.kpi_id)}
                      >
                        <ChevronRight
                          aria-hidden
                          className={cn(
                            "transition-transform",
                            expanded && "rotate-90",
                          )}
                        />
                      </Button>
                    </TableCell>
                    <TableCell className="whitespace-normal">
                      <span className="inline-flex flex-wrap items-center gap-2">
                        <span className="font-medium">{s.kpi_name}</span>
                        {s.out_of_date && (
                          <Badge variant="warning">Out of date</Badge>
                        )}
                      </span>
                      <p className="m-0 text-xs text-subtle-foreground">
                        {systems.find((x) => x.id === s.source_system_id)
                          ?.name ?? "Data Warehouse"}
                      </p>
                    </TableCell>
                    <TableCell>
                      <ChangeBadge suggestion={s} />
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      {linkSummary(s)}
                    </TableCell>
                    <TableCell className="text-xs">
                      <SqlSummary suggestion={s} />
                    </TableCell>
                    <TableCell>
                      <div className="flex justify-end">
                        <SuggestionActions
                          workspaceId={workspaceId}
                          suggestion={s}
                          onEdit={() => onEdit(s.kpi_id)}
                          onDelete={
                            onDelete ? () => onDelete(s.kpi_id) : undefined
                          }
                        />
                      </div>
                    </TableCell>
                  </TableRow>
                  {expanded && (
                    <TableRow className="bg-surface hover:bg-surface">
                      <TableCell
                        colSpan={6}
                        className="border-t-0 ps-14 pt-3 pb-4 whitespace-normal"
                      >
                        <SuggestionDetails suggestion={s} />
                      </TableCell>
                    </TableRow>
                  )}
                </Fragment>
              );
            })}
          </TableBody>
        </Table>
      </TableCard>
    </>
  );
}

/** The Link suggestions tab's Skipped section: what the latest Auto-link run skipped
 * (rendered only for members who edit KPIs). */
function AutoLinkSkipped({
  workspaceId,
  run,
}: {
  workspaceId: string;
  run: string | null;
}) {
  const skipped = useAutoLinkSkipped(workspaceId, run, true);
  const dismiss = useDismissAutoLinkSkipped(workspaceId);
  return (
    <SkippedSection
      items={skipped.data ?? []}
      intro="The AI answered these KPIs, but the answers failed DAWAM's checks after 2 fix rounds. Nothing to accept."
      showAction={false}
      canDismiss
      dismissing={dismiss.isPending}
      dismissError={dismiss.error}
      onDismiss={() => dismiss.mutate()}
    />
  );
}
