// Auto-link (spec §6.13): the button that starts the AI job for every KPI without links or for
// one KPI, its status bar, and the Link suggestions the job leaves for a user to accept, edit
// or reject. Nothing changes until a suggestion is accepted.
import { Loader2, Trash2, TriangleAlert, Wand, X } from "lucide-react";
import { useState } from "react";

import { ApiError } from "../api/client";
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
  type LinkSuggestion,
} from "../api/kpiAutoLink";
import type { SourceSystem } from "../api/systems";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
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
import {
  EmptyState,
  ErrorText,
  TableCard,
  linkButtonClasses,
  monoClasses,
} from "./parts";

export const AUTO_LINK_TIP =
  "Starts an AI job that reads the KPI's words and the model, and suggests links. Nothing changes until you accept.";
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
  starting: boolean;
  start: (kpiId: string | null) => void;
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
  const list = suggestions.data ?? [];
  return {
    job: job.data ?? null,
    running: isAutoLinkRunning(job.data),
    suggestions: list,
    waiting: new Map(list.map((s) => [s.kpi_id, s])),
    noModel,
    starting: start.isPending,
    start: (kpiId) =>
      start.mutate(kpiId, {
        onError: (error) =>
          toast.error(
            error instanceof ApiError && error.code === "kpi_auto_link_running"
              ? BUSY_TIP
              : `Could not start: ${error.message}`,
          ),
      }),
  };
}

/**
 * Auto-link on all KPIs (`kpiId` null) or on one. While any job runs every button is disabled;
 * the one being linked reads "Auto-linking…". A KPI with a current suggestion waiting
 * shows "Suggestion waiting" instead, which opens the Link suggestions tab. Clicks do not reach the
 * table row around it.
 */
export function AutoLinkButton({
  auto,
  kpiId,
  label = "Auto-link",
  size,
  onOpenSuggestions,
}: {
  auto: AutoLink;
  kpiId: string | null;
  label?: string;
  size?: "sm" | "default";
  onOpenSuggestions: () => void;
}) {
  // A stale suggestion can only be rejected, so its KPI can start Auto-link again.
  if (kpiId !== null && auto.waiting.get(kpiId)?.stale === false) {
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
  const mine =
    auto.running &&
    (kpiId === null ? auto.job?.scope === "all" : auto.job?.kpi_id === kpiId);
  const tip = auto.noModel
    ? NO_MODEL_TIP
    : auto.running
      ? mine
        ? "Auto-linking now"
        : BUSY_TIP
      : AUTO_LINK_TIP;
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span tabIndex={0}>
          <Button
            type="button"
            size={size}
            disabled={auto.noModel || auto.running || auto.starting}
            onClick={(event) => {
              event.stopPropagation();
              auto.start(kpiId);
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
  onOpenSuggestions,
}: {
  auto: AutoLink;
  kpis: readonly Kpi[];
  onOpenSuggestions: () => void;
}) {
  const [dismissed, setDismissed] = useState<string | null>(null);
  const job = auto.job;
  if (job === null) {
    return null;
  }
  const name = kpis.find((k) => k.id === job.kpi_id)?.name ?? "this KPI";
  if (auto.running) {
    const reads = kpis.filter(
      (k) => k.link_count === 0 && !k.not_computable,
    ).length;
    return (
      <StatusBar tone="running">
        <Loader2
          aria-hidden
          className="mt-0.5 size-4 shrink-0 text-info motion-safe:animate-spin"
        />
        <Message
          title={
            job.scope === "all"
              ? `Auto-linking ${plural(reads, "KPI", "KPIs")}…`
              : `Auto-linking ${name}…`
          }
        >
          The AI reads each KPI&apos;s words and the model. You can leave this
          page.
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
            : `${name}: no valid links to suggest`
      : `${linked} linked, ${cannot} can't be computed, ${skipped} skipped`;
  const notes = [
    skipped > 0 && "Skipped in Link suggestions lists why.",
    unchanged > 0 &&
      `${plural(unchanged, "KPI already links", "KPIs already link")} as suggested.`,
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

const columnLabel = (link: LinkSuggestion["columns"][number]) =>
  `${link.layer}.${link.table_name}.${link.column_name}`;

function ColumnList({ columns }: { columns: LinkSuggestion["columns"] }) {
  return (
    <ul className="m-0 flex list-none flex-col gap-0.5 p-0">
      {columns.map((c) => (
        <li key={c.dw_column_id} className={cn(monoClasses, "text-xs")}>
          {columnLabel(c)}
        </li>
      ))}
    </ul>
  );
}

/** The suggested columns, one per line, or what the model lacks to compute the KPI. For a KPI
 * that is linked already it reads "Change links": the current columns, then the suggestion. */
export function SuggestionText({ suggestion }: { suggestion: LinkSuggestion }) {
  if (suggestion.current_columns.length > 0) {
    return (
      <div className="flex flex-col gap-1">
        <span className="text-xs font-medium text-foreground">
          Change links
        </span>
        <ColumnList columns={suggestion.current_columns} />
        <span aria-hidden className="text-subtle-foreground">
          →
        </span>
        <SuggestedText suggestion={suggestion} />
      </div>
    );
  }
  return <SuggestedText suggestion={suggestion} />;
}

function SuggestedText({ suggestion }: { suggestion: LinkSuggestion }) {
  if (suggestion.columns.length > 0) {
    return <ColumnList columns={suggestion.columns} />;
  }
  return (
    <span className="flex flex-col items-start gap-1 text-sm text-muted-foreground">
      <ReasonBadge reason={suggestion.cannot_compute_reason} />
      <span>
        <ReasonText
          reason={suggestion.cannot_compute_reason}
          tables={suggestion.staging_tables}
          note={suggestion.cannot_compute_note}
        />
      </span>
    </span>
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
      className="inline-flex gap-1"
      onClick={(event) => event.stopPropagation()}
    >
      {!stale && (
        <>
          <Button
            type="button"
            size="sm"
            variant="primary"
            disabled={busy}
            onClick={() =>
              accept.mutate(suggestion, {
                onSuccess: () =>
                  toast.success(`${suggestion.kpi_name}: suggestion accepted.`),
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
          <Button type="button" size="sm" disabled={busy} onClick={onEdit}>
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
      {suggestion.out_of_date && (
        <span className="text-xs text-warning-strong">
          {outOfDateText(suggestion)}
        </span>
      )}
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
  onEdit,
  onDelete,
}: {
  workspaceId: string;
  /** On a Source System's KPIs page: Accept all accepts only that system's suggestions. */
  systemId?: string | null;
  suggestions: readonly LinkSuggestion[];
  systems: readonly SourceSystem[];
  onEdit: (kpiId: string) => void;
  /** Delete a KPI the model can't compute (opens the delete confirmation). */
  onDelete?: (kpiId: string) => void;
}) {
  const acceptAll = useAcceptAllLinkSuggestions(workspaceId);
  // The tab shows only for members who edit KPIs, so the Skipped list is theirs to read.
  const job = useAutoLinkJob(workspaceId, true).data ?? null;
  const skipped = (
    <SkippedSection
      workspaceId={workspaceId}
      run={job ? `${job.job_id}:${job.finished_at ?? ""}` : null}
    />
  );
  if (suggestions.length === 0) {
    return (
      <>
        {skipped}
        <EmptyState title="No link suggestions">
          Start Auto-link KPIs to have the AI suggest links for the KPIs that
          have none.
        </EmptyState>
      </>
    );
  }
  return (
    <>
      {skipped}
      <div className="flex flex-wrap items-center gap-3">
        <p className="m-0 min-w-0 flex-1 text-sm text-muted-foreground">
          {plural(suggestions.length, "suggestion", "suggestions")} from
          Auto-link. Accepting saves the links, or marks the KPI as not
          computable yet.
        </p>
        <Button
          type="button"
          disabled={acceptAll.isPending}
          onClick={() =>
            acceptAll.mutate(systemId, {
              onSuccess: (done) =>
                toast.success(
                  `${plural(done.accepted, "suggestion", "suggestions")} accepted.` +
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
              <TableHead>KPI</TableHead>
              <TableHead>Suggestion</TableHead>
              <TableHead>
                <span className="sr-only">Actions</span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {suggestions.map((s) => (
              <TableRow key={s.kpi_id}>
                <TableCell className="align-top whitespace-normal">
                  <span className="font-medium">{s.kpi_name}</span>
                  {s.out_of_date && (
                    <Badge variant="warning" className="ms-2">
                      Out of date
                    </Badge>
                  )}
                  <p className="m-0 mt-0.5 text-xs text-muted-foreground">
                    {systems.find((x) => x.id === s.source_system_id)?.name ??
                      "Data Warehouse"}
                  </p>
                </TableCell>
                <TableCell className="align-top whitespace-normal">
                  <SuggestionText suggestion={s} />
                  {s.out_of_date && (
                    <p className="m-0 mt-1 text-xs text-subtle-foreground">
                      {outOfDateText(s)}
                    </p>
                  )}
                </TableCell>
                <TableCell className="align-top">
                  <div className="flex justify-end">
                    <SuggestionActions
                      workspaceId={workspaceId}
                      suggestion={s}
                      onEdit={() => onEdit(s.kpi_id)}
                      onDelete={onDelete ? () => onDelete(s.kpi_id) : undefined}
                    />
                  </div>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </TableCard>
    </>
  );
}

/**
 * Skipped (N): the KPIs the latest Auto-link run could not suggest for, with the reasons,
 * collapsed at the top of the tab. Nothing to accept; the X hides it for every member until a
 * later run skips something.
 */
function SkippedSection({
  workspaceId,
  run,
}: {
  workspaceId: string;
  run: string | null;
}) {
  const skipped = useAutoLinkSkipped(workspaceId, run, true);
  const dismiss = useDismissAutoLinkSkipped(workspaceId);
  const [open, setOpen] = useState(false);
  const items = skipped.data ?? [];
  if (items.length === 0) {
    return null;
  }
  return (
    <section
      aria-label="Skipped"
      className="rounded-pill border border-warning bg-warning-subtle text-sm"
    >
      <div className="flex items-center gap-2.5 px-3.5 py-3">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen((o) => !o)}
          className="flex min-w-0 flex-1 cursor-pointer items-center gap-2.5 text-start"
        >
          <TriangleAlert
            aria-hidden
            className="size-4 shrink-0 text-warning-strong"
          />
          <span className="font-semibold">Skipped ({items.length})</span>
          <span className="text-muted-foreground">
            The AI answered these KPIs, but the answers failed DAWAM&apos;s
            checks. Nothing to accept.
          </span>
          <span className="ms-auto text-xs text-muted-foreground">
            {open ? "Hide" : "Show"}
          </span>
        </button>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          aria-label="Dismiss skipped"
          title="Hide this list for everyone"
          disabled={dismiss.isPending}
          onClick={() => dismiss.mutate()}
        >
          <X aria-hidden />
        </Button>
      </div>
      {open && (
        <ul className="m-0 flex list-none flex-col border-t border-warning p-0">
          {items.map((item, i) => (
            <li
              key={i}
              className={cn(
                "grid grid-cols-12 items-start gap-3 px-3.5 py-3 text-sm",
                i > 0 && "border-t border-warning",
              )}
            >
              <span className={cn(monoClasses, "col-span-4 break-all")}>
                {item.target}
              </span>
              <span className="col-span-8 text-muted-foreground">
                {item.reason}
              </span>
            </li>
          ))}
        </ul>
      )}
      {dismiss.isError && <ErrorText>{dismiss.error.message}</ErrorText>}
    </section>
  );
}
