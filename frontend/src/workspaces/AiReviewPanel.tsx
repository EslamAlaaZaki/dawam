"use client";

import { AiButton, useWorkspaceAiOff } from "./WorkspaceAiControls";

import { Ban, Gauge, MessageCircle, RotateCcw, Sparkle } from "lucide-react";
import { useState, type ReactNode } from "react";

import {
  useAiReviews,
  useDismissAiFinding,
  useRestoreAiFinding,
  useStartAiReview,
  type AiReview,
  type AiReviewArea,
  type AiReviewFinding,
} from "../api/aiReview";
import { useMe } from "../api/queries";
import { allows, type Workspace } from "../api/workspaces";
import { PageHeader } from "../components/PageHeader";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { FieldSelect } from "../components/ui/field-select";
import { Label } from "../components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../components/ui/tabs";
import { Textarea } from "../components/ui/textarea";
import { cn } from "../lib/utils";
import { Loading } from "../shell/Loading";
import {
  aiReviewFindingContext,
  aiReviewPrompt,
  type AssistantRequest,
} from "./assistantRequests";
import { GRADE_VARIANTS, dateTime, plural } from "./checksParts";
import { openJobs } from "./JobsButton";
import { EmptyState, ErrorText, monoClasses } from "./parts";

type Severity = AiReviewFinding["severity"];
type Tab = "findings" | "dismissed";

const AREAS: { key: AiReviewArea; label: string }[] = [
  { key: "kpis", label: "KPIs" },
  { key: "staging", label: "Staging" },
  { key: "core", label: "Core" },
  { key: "mart", label: "Mart" },
];
const AREA_LABELS = Object.fromEntries(AREAS.map((a) => [a.key, a.label])) as Record<
  AiReviewArea,
  string
>;

const SEVERITIES: { key: Severity; label: string; dot: string; badge: "danger" | "warning" | "info" }[] = [
  { key: "high", label: "High", dot: "bg-danger", badge: "danger" },
  { key: "medium", label: "Medium", dot: "bg-warning", badge: "warning" },
  { key: "low", label: "Low", dot: "bg-info", badge: "info" },
];
const SEVERITY = Object.fromEntries(SEVERITIES.map((s) => [s.key, s])) as Record<
  Severity,
  (typeof SEVERITIES)[number]
>;

/** An area score's bar: green from 80, amber from 60, red below. */
const barClass = (score: number) =>
  score >= 80 ? "bg-success" : score >= 60 ? "bg-warning" : "bg-danger";

const deltaLine = (delta: number) =>
  delta === 0
    ? "Same as the review before"
    : `${delta > 0 ? "+" : ""}${delta} since the review before`;

const stripClasses =
  "flex flex-wrap items-center justify-between gap-x-3 gap-y-2 rounded-pill border border-border px-3.5 py-2.5 text-sm";

function Strip({
  tone = "neutral",
  action,
  role,
  className,
  children,
}: {
  tone?: "neutral" | "info" | "danger";
  action?: ReactNode;
  role?: "status" | "alert";
  className?: string;
  children: ReactNode;
}) {
  return (
    <div
      role={role}
      className={cn(
        stripClasses,
        tone === "info" && "bg-info-subtle text-info-strong",
        tone === "danger" && "bg-danger-subtle text-danger-strong",
        tone === "neutral" && "bg-surface text-muted-foreground",
        className,
      )}
    >
      <span className="min-w-0 flex-1">{children}</span>
      {action}
    </div>
  );
}

function LinkButton({ onClick, children }: { onClick: () => void; children: ReactNode }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="cursor-pointer text-sm text-primary hover:underline"
    >
      {children}
    </button>
  );
}

/**
 * The AI review page (spec §6.11): Run AI review starts a background job where the AI scores
 * each area of the whole Data Warehouse out of 100 and lists findings, high severity first.
 * Advice only, separate from the Checks score. History shows earlier reviews; Explain asks
 * the Assistant about one finding. On the latest review an editor dismisses a finding the AI
 * got wrong (it moves to the Dismissed tab and leaves the score) and restores it.
 */
export function AiReviewPanel({
  workspace,
  onAsk,
}: {
  workspace: Workspace;
  /** Asks the assistant about a finding. */
  onAsk: (request: Omit<AssistantRequest, "nonce">) => void;
}) {
  const reviews = useAiReviews(workspace.id);
  const start = useStartAiReview(workspace.id);
  const dismiss = useDismissAiFinding(workspace.id);
  const restore = useRestoreAiFinding(workspace.id);
  const me = useMe().data;
  const [selected, setSelected] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("findings");
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [area, setArea] = useState<AiReviewArea | "all">("all");
  const [category, setCategory] = useState<string>("all");
  const [asked, setAsked] = useState<number | null>(null);

  const archived = workspace.status === "archived";
  const canEdit = allows(workspace, "dw_schema.edit");
  const canAsk = allows(workspace, "assistant.ask") && !archived;
  const noModel = useWorkspaceAiOff(workspace.id, reviews.data?.has_agent_model === false);

  if (reviews.isPending) {
    return <Loading />;
  }
  if (reviews.isError) {
    return (
      <section aria-labelledby="folder-title" className="flex flex-col gap-6">
        <PageHeader title={<Title />} />
        <ErrorText>Could not load the AI reviews: {reviews.error.message}</ErrorText>
      </section>
    );
  }

  const data = reviews.data;
  const items = data.items;
  const running = data.running_job_id != null || start.isPending;
  const canRun = canEdit && !archived && !noModel;
  const latest = items[0];
  const index = Math.max(
    0,
    items.findIndex((r) => r.id === selected),
  );
  const review: AiReview | undefined = items[index];
  const earlier = review != null && index > 0;

  const openTab = (next: Tab) => {
    setTab(next);
    setEditing(null);
    setArea("all");
    setCategory("all");
  };
  const reset = (id: string | null) => {
    setSelected(id);
    openTab("findings");
    setAsked(null);
  };

  const run = () => start.mutate();
  const runButton = (label = "Run AI review") => (
    <span
      title={
        archived
          ? "This Workspace is archived"
          : noModel
            ? undefined
            : "Starts a background job that reviews the whole Data Warehouse"
      }
    >
      <AiButton
        off={noModel}
        type="button"
        variant="primary"
        disabled={!canRun || running}
        onClick={run}
      >
        {running ? "Running AI review…" : label}
      </AiButton>
    </span>
  );

  const header = (
    <PageHeader
      title={<Title />}
      actions={
        <>
          {items.length > 0 && (
            <FieldSelect
              aria-label="History"
              className="h-8 w-auto"
              value={review?.id ?? ""}
              onValueChange={(value) => reset(value === latest?.id ? null : value)}
              options={items.map((r, i) => ({
                value: r.id,
                label: `${i === 0 ? "Latest · " : ""}${dateTime(r.created_at)}`,
              }))}
            />
          )}
          {canEdit && runButton()}
        </>
      }
    />
  );

  const strips = (
    <>
      {data.running_job_id != null && (
        <Strip tone="info" role="status">
          <b className="font-medium">AI review is running</b> as a background job (see Jobs).
          You can leave this page; the new review shows here when it finishes.
          {items.length > 0 && " Until then you see the latest one."}
        </Strip>
      )}
      {data.last_failure_at && (
        <Strip
          tone="danger"
          role="alert"
          action={<LinkButton onClick={openJobs}>See the job</LinkButton>}
        >
          <b className="font-medium">The last AI review failed</b> on{" "}
          {dateTime(data.last_failure_at)}: {data.last_failure_reason}
          {items.length > 0 && " The findings below are from the review before it."}
        </Strip>
      )}
      {start.isError && <ErrorText>Could not start the AI review: {start.error.message}</ErrorText>}
      {dismiss.isError && (
        <ErrorText>Could not dismiss the finding: {dismiss.error.message}</ErrorText>
      )}
      {restore.isError && (
        <ErrorText>Could not restore the finding: {restore.error.message}</ErrorText>
      )}
      {archived ? (
        <Strip>
          This Workspace is archived: earlier reviews stay readable, and new ones can&apos;t
          run.
        </Strip>
      ) : !canEdit ? (
        <Strip>
          Owners and editors can run an AI review. You can read the findings and use Explain.
        </Strip>
      ) : noModel ? (
        <Strip>
          This Workspace has no agent model, so an AI review can&apos;t run. An owner sets one
          in AI settings.
        </Strip>
      ) : null}
      {earlier && (
        <Strip action={<LinkButton onClick={() => reset(null)}>Back to latest</LinkButton>}>
          You&apos;re looking at an earlier review ({dateTime(review.created_at)}). The model
          may have changed since.
        </Strip>
      )}
    </>
  );

  if (!review) {
    return (
      <section aria-labelledby="folder-title" className="flex flex-col gap-6">
        {header}
        <div className="flex flex-col gap-2">{strips}</div>
        {data.running_job_id != null ? (
          <EmptyState icon={<Sparkle />} title="The first AI review is running">
            The findings show here when the job finishes. You can leave this page meanwhile.
          </EmptyState>
        ) : (
          <EmptyState icon={<Sparkle />} title="No AI review yet">
            Run one to have the AI read the whole Data Warehouse, score each area out of 100
            and list what to look at, high severity first. It runs in the background and
            takes a few minutes.
            {canEdit && <span className="mt-3 block">{runButton()}</span>}
          </EmptyState>
        )}
      </section>
    );
  }

  const failed = data.last_failure_at != null;
  const author = review.created_by?.display_name ?? "a former member";

  return (
    <section aria-labelledby="folder-title" className="flex flex-col gap-6">
      {header}
      <p className="-mt-3 flex flex-wrap items-center gap-1.5 text-sm text-muted-foreground">
        <i
          aria-hidden
          className={cn("size-1.5 rounded-full", failed ? "bg-danger" : "bg-success")}
        />
        Reviewed {dateTime(review.created_at)} by {author} · read{" "}
        {plural(review.tables_read, "table", "tables")} and{" "}
        {plural(review.kpis_read, "KPI", "KPIs")}
      </p>
      <div className="flex flex-col gap-2 empty:hidden">{strips}</div>
      <ScoreCard
        review={review}
        before={items[index + 1]}
        onSeeDismissed={() => openTab("dismissed")}
      />
      <Findings
        review={review}
        tab={tab}
        onTab={openTab}
        area={area}
        category={category}
        onArea={setArea}
        onCategory={setCategory}
        canAsk={canAsk}
        aiOff={noModel}
        asked={asked}
        meId={me?.id}
        canChange={canEdit && !archived && !earlier}
        busy={dismiss.isPending || restore.isPending}
        editing={editing}
        draft={draft}
        onDraft={setDraft}
        onEdit={(id) => {
          setEditing(id);
          setDraft("");
        }}
        onDismiss={(id) =>
          dismiss.mutate(
            { reviewId: review.id, findingId: id, reason: draft },
            {
              onSuccess: () => {
                setEditing(null);
                setDraft("");
              },
            },
          )
        }
        onRestore={(id) => restore.mutate({ reviewId: review.id, findingId: id })}
        onAsk={(finding, i) => {
          setAsked(i);
          onAsk({
            prompt: aiReviewPrompt(finding),
            context: aiReviewFindingContext(review.id, i, finding),
          });
        }}
      />
    </section>
  );
}

function Title() {
  return (
    <span id="folder-title" className="inline-flex items-center gap-2">
      AI review
      <span aria-hidden className="text-base text-ai-from">
        ✦
      </span>
    </span>
  );
}

function ScoreCard({
  review,
  before,
  onSeeDismissed,
}: {
  review: AiReview;
  before?: AiReview;
  onSeeDismissed: () => void;
}) {
  const scored = AREAS.filter((a) => review.area_scores[a.key] != null);
  const delta =
    review.score != null && before?.score != null ? review.score - before.score : null;
  const dismissed = review.findings.filter((f) => f.dismissed != null).length;
  return (
    <section
      aria-labelledby="ai-score-title"
      className="grid items-center gap-x-8 gap-y-4 rounded-pill border border-border bg-surface-raised p-4 md:grid-cols-[minmax(0,1fr)_minmax(0,1.6fr)]"
    >
      <div className="flex min-w-0 flex-col gap-2">
        <span
          id="ai-score-title"
          className="flex items-center gap-2 text-sm font-medium text-muted-foreground [&_svg]:size-4 [&_svg]:text-subtle-foreground"
        >
          <Gauge aria-hidden />
          AI score
        </span>
        {review.score != null ? (
          <span className="flex items-baseline gap-2 text-3xl font-semibold tabular-nums">
            {review.score}
            <small className="text-sm font-normal text-muted-foreground">/ 100</small>
            {review.grade && (
              <Badge variant={GRADE_VARIANTS[review.grade]} className="self-center">
                Grade {review.grade}
              </Badge>
            )}
          </span>
        ) : (
          <span className="text-3xl font-semibold text-muted-foreground">Not scored</span>
        )}
        <p className="text-sm text-muted-foreground">
          {delta !== null && `${deltaLine(delta)}. `}
          {scored.length === AREAS.length
            ? "The average of the four areas, each worked out from its findings."
            : `The average of the ${plural(scored.length, "scored area", "scored areas")}, each worked out from its findings.`}
        </p>
        {dismissed > 0 && review.score_with_dismissed != null && (
          <p className="flex flex-wrap items-center gap-1.5 rounded-md bg-muted px-2.5 py-2 text-sm text-muted-foreground">
            <span>
              Includes your edits: {plural(dismissed, "dismissed finding", "dismissed findings")}{" "}
              left out. With them the score would be {review.score_with_dismissed}.
            </span>
            <LinkButton onClick={onSeeDismissed}>See dismissed</LinkButton>
          </p>
        )}
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        {AREAS.map((a) => {
          const area = review.area_scores[a.key];
          return (
            <div
              key={a.key}
              role="group"
              aria-label={a.label}
              className="flex min-w-0 flex-col gap-1.5 rounded-pill border border-border px-3 py-2.5"
            >
              <span className="flex items-baseline justify-between text-sm font-medium text-muted-foreground">
                {a.label}
                {area ? (
                  <b className="text-lg font-semibold text-foreground tabular-nums">
                    {area.score}
                  </b>
                ) : (
                  <span className="text-sm font-normal text-subtle-foreground">Not scored</span>
                )}
              </span>
              <span aria-hidden className="h-1 overflow-hidden rounded-full bg-muted">
                {area && (
                  <i
                    data-bar
                    style={{ width: `${area.score}%` }}
                    className={cn("block h-full", barClass(area.score))}
                  />
                )}
              </span>
              <span className="text-xs text-muted-foreground">
                {area ? area.reason : `Nothing to score in ${a.label} yet.`}
              </span>
            </div>
          );
        })}
      </div>
    </section>
  );
}

function Chip({
  pressed,
  label,
  count,
  onClick,
}: {
  pressed: boolean;
  label: string;
  count: number;
  onClick: () => void;
}) {
  return (
    <Button
      type="button"
      size="sm"
      variant="secondary"
      aria-pressed={pressed}
      onClick={onClick}
      className={cn(
        "border-border font-normal text-muted-foreground",
        pressed && "border-primary bg-primary-subtle font-medium text-primary",
      )}
    >
      {label}
      <span className={cn("tabular-nums", !pressed && "text-subtle-foreground")}>
        {count}
      </span>
    </Button>
  );
}

function Findings({
  review,
  tab,
  onTab,
  area,
  category,
  onArea,
  onCategory,
  canAsk,
  aiOff,
  asked,
  onAsk,
  meId,
  canChange,
  busy,
  editing,
  draft,
  onDraft,
  onEdit,
  onDismiss,
  onRestore,
}: {
  review: AiReview;
  tab: Tab;
  onTab: (tab: Tab) => void;
  area: AiReviewArea | "all";
  category: string;
  onArea: (area: AiReviewArea | "all") => void;
  onCategory: (category: string) => void;
  canAsk: boolean;
  aiOff: boolean;
  asked: number | null;
  onAsk: (finding: AiReviewFinding, index: number) => void;
  /** The signed-in user, named "you" on what they dismissed. */
  meId?: string;
  /** Dismiss and Restore: an editor on the latest review. */
  canChange: boolean;
  busy: boolean;
  editing: string | null;
  draft: string;
  onDraft: (draft: string) => void;
  onEdit: (findingId: string | null) => void;
  onDismiss: (findingId: string) => void;
  onRestore: (findingId: string) => void;
}) {
  const all = review.findings.map((finding, index) => ({ finding, index }));
  const open = all.filter((f) => f.finding.dismissed == null);
  const gone = all.filter((f) => f.finding.dismissed != null);
  const inDismissed = tab === "dismissed";
  const pool = inDismissed ? gone : open;
  const count = (severity: Severity) =>
    pool.filter((f) => f.finding.severity === severity).length;
  const categories = [
    ...pool.reduce(
      (m, { finding }) => m.set(finding.category, (m.get(finding.category) ?? 0) + 1),
      new Map<string, number>(),
    ),
  ].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  const shown = pool.filter(
    ({ finding }) =>
      (area === "all" || finding.area === area) &&
      (category === "all" || finding.category === category),
  );

  const body =
    all.length === 0 ? (
      <p className="text-sm text-muted-foreground">No findings: the AI found nothing to flag.</p>
    ) : (
      <div className="flex flex-col gap-3">
        {inDismissed && (
          <Strip className="text-base">
            Dismissed findings don&apos;t count in the score and stay dismissed in later
            reviews. The next AI review is told not to raise them again. Restore one to count it
            again.
          </Strip>
        )}
        {pool.length === 0 ? (
          inDismissed ? (
            <EmptyState title="Nothing dismissed">
              Dismiss a finding the AI got wrong: it leaves the score and stays dismissed in later
              reviews.
            </EmptyState>
          ) : (
            <EmptyState title="No findings to show">
              Every finding here is dismissed, or none match these filters.
            </EmptyState>
          )
        ) : (
          <>
            <div className="flex flex-col gap-2">
              <div role="group" aria-label="Area" className="flex flex-wrap items-center gap-1.5">
                <span className="w-16 text-xs font-medium text-subtle-foreground">Area</span>
                <Chip
                  pressed={area === "all"}
                  label="All"
                  count={pool.length}
                  onClick={() => onArea("all")}
                />
                {AREAS.map((a) => (
                  <Chip
                    key={a.key}
                    pressed={area === a.key}
                    label={a.label}
                    count={pool.filter((f) => f.finding.area === a.key).length}
                    onClick={() => onArea(a.key)}
                  />
                ))}
              </div>
              <div
                role="group"
                aria-label="Category"
                className="flex flex-wrap items-center gap-1.5"
              >
                <span className="w-16 text-xs font-medium text-subtle-foreground">Category</span>
                <Chip
                  pressed={category === "all"}
                  label="All"
                  count={pool.length}
                  onClick={() => onCategory("all")}
                />
                {categories.map(([name, n]) => (
                  <Chip
                    key={name}
                    pressed={category === name}
                    label={name}
                    count={n}
                    onClick={() => onCategory(name)}
                  />
                ))}
              </div>
            </div>
            {shown.length !== pool.length && (
              <p className="text-sm text-muted-foreground tabular-nums">
                Showing {shown.length} of {plural(pool.length, "finding", "findings")}, high
                first.
              </p>
            )}
            {shown.length > 0 ? (
              <ul
                aria-label={inDismissed ? "Dismissed findings" : "Findings"}
                className="m-0 flex list-none flex-col overflow-hidden rounded-pill border border-border bg-surface-raised p-0"
              >
                {shown.map(({ finding, index }) => (
                  <FindingRow
                    key={finding.id}
                    finding={finding}
                    inDismissed={inDismissed}
                    canAsk={canAsk}
                    aiOff={aiOff}
                    asked={asked === index}
                    onAsk={() => onAsk(finding, index)}
                    meId={meId}
                    canChange={canChange}
                    busy={busy}
                    editing={editing === finding.id}
                    draft={draft}
                    onDraft={onDraft}
                    onEdit={(on) => onEdit(on ? finding.id : null)}
                    onDismiss={() => onDismiss(finding.id)}
                    onRestore={() => onRestore(finding.id)}
                  />
                ))}
              </ul>
            ) : (
              <EmptyState className="py-6">
                No findings match these filters.
                <span className="mt-1 block">
                  <LinkButton
                    onClick={() => {
                      onArea("all");
                      onCategory("all");
                    }}
                  >
                    Clear filters
                  </LinkButton>
                </span>
              </EmptyState>
            )}
          </>
        )}
      </div>
    );

  return (
    <Tabs
      value={tab}
      onValueChange={(value) => onTab(value as Tab)}
      className="gap-3"
    >
      <div className="flex flex-wrap items-end justify-between gap-3 border-b border-border">
        <TabsList aria-label="Findings" className="gap-1 border-b-0 px-0">
          {(
            [
              ["findings", "Findings", open.length],
              ["dismissed", "Dismissed", gone.length],
            ] as const
          ).map(([value, label, n]) => (
            <TabsTrigger
              key={value}
              value={value}
              className="flex h-9 cursor-pointer items-center gap-2 px-3 py-0 font-normal data-[state=active]:font-medium"
            >
              {label}
              <span className="h-5 min-w-5 rounded-md bg-muted px-1.5 text-xs leading-5 font-medium text-subtle-foreground tabular-nums">
                {n}
              </span>
            </TabsTrigger>
          ))}
        </TabsList>
        <span className="flex gap-3 pb-2 text-sm text-muted-foreground tabular-nums">
          {SEVERITIES.map((s) => (
            <span key={s.key} className="inline-flex items-center gap-1.5">
              <i aria-hidden className={cn("size-1.5 rounded-full", s.dot)} />
              {count(s.key)} {s.key}
            </span>
          ))}
        </span>
      </div>
      <TabsContent value="findings">{body}</TabsContent>
      <TabsContent value="dismissed">{body}</TabsContent>
    </Tabs>
  );
}

function FindingRow({
  finding,
  inDismissed,
  canAsk,
  aiOff,
  asked,
  onAsk,
  meId,
  canChange,
  busy,
  editing,
  draft,
  onDraft,
  onEdit,
  onDismiss,
  onRestore,
}: {
  finding: AiReviewFinding;
  inDismissed: boolean;
  canAsk: boolean;
  aiOff: boolean;
  asked: boolean;
  onAsk: () => void;
  meId?: string;
  canChange: boolean;
  busy: boolean;
  editing: boolean;
  draft: string;
  onDraft: (draft: string) => void;
  onEdit: (on: boolean) => void;
  onDismiss: () => void;
  onRestore: () => void;
}) {
  const severity = SEVERITY[finding.severity];
  const dismissal = finding.dismissed;
  const reasonId = `dismiss-reason-${finding.id}`;
  const by =
    dismissal?.by == null
      ? "a former member"
      : dismissal.by.user_id === meId
        ? "you"
        : dismissal.by.display_name;
  const actions = !inDismissed && !editing && (canAsk || canChange);
  return (
    <li
      aria-label={finding.title}
      className={cn(
        "grid grid-cols-[1rem_minmax(0,1fr)] gap-x-3 gap-y-1 border-b border-border px-4 py-3.5 transition-colors duration-120 last:border-b-0 hover:bg-surface sm:grid-cols-[1rem_minmax(0,1fr)_auto]",
        inDismissed && "opacity-85",
      )}
    >
      <i aria-hidden className={cn("mt-1.5 size-2.5 rounded-full", severity.dot)} />
      <div className="flex min-w-0 flex-col gap-1.5">
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          <Badge variant={severity.badge}>{severity.label}</Badge>
          <Badge>{AREA_LABELS[finding.area]}</Badge>
          <span className="text-subtle-foreground">{finding.category}</span>
        </div>
        <span className="font-medium">{finding.title}</span>
        {finding.table && <span className={monoClasses}>{finding.table}</span>}
        <p className="text-sm text-muted-foreground">{finding.detail}</p>
        {finding.suggestion && (
          <p className="mt-0.5 rounded-md border border-border bg-surface px-2.5 py-2 text-sm">
            <b className="font-medium">Suggestion: </b>
            {finding.suggestion}
          </p>
        )}
        {inDismissed && dismissal && (
          <div className="mt-0.5 flex flex-col gap-0.5 rounded-md border border-border bg-surface px-2.5 py-2 text-sm">
            <span className="text-subtle-foreground">
              Dismissed by {by}
              {dismissal.earlier && " in an earlier review"} · {dateTime(dismissal.at)}
            </span>
            <span>
              <b className="font-medium">Reason: </b>
              {dismissal.reason || "No reason given."}
            </span>
          </div>
        )}
        {editing && (
          <div className="mt-1 flex flex-col gap-2 rounded-pill border border-border-strong bg-surface-raised p-3">
            <Label htmlFor={reasonId} className="text-xs text-muted-foreground">
              Why dismiss it? (optional)
            </Label>
            <Textarea
              id={reasonId}
              rows={2}
              value={draft}
              maxLength={500}
              onChange={(event) => onDraft(event.target.value)}
              placeholder="For example: Oracle stores booleans as NUMBER(1), so = 1 is right."
              className="resize-y"
            />
            <span className="text-xs text-subtle-foreground">
              It leaves the score now and stays dismissed in later reviews. The next review gets
              your reason and won&apos;t raise it again.
            </span>
            <div className="flex gap-2">
              <Button type="button" disabled={busy} onClick={onDismiss}>
                Dismiss finding
              </Button>
              <Button type="button" variant="ghost" onClick={() => onEdit(false)}>
                Cancel
              </Button>
            </div>
          </div>
        )}
      </div>
      {actions && (
        <div className="col-start-2 flex flex-col items-start gap-1 sm:col-start-auto sm:items-end">
          <div className="flex gap-1.5">
            {canAsk && (
              <AiButton
                off={aiOff}
                type="button"
                size="sm"
                title="Asks the Assistant about this finding"
                onClick={onAsk}
              >
                <MessageCircle aria-hidden />
                Explain
              </AiButton>
            )}
            {canChange && (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                title="Marks this finding as wrong: it leaves the score"
                onClick={() => onEdit(true)}
              >
                <Ban aria-hidden />
                Dismiss
              </Button>
            )}
          </div>
          {asked && (
            <span className="max-w-40 text-xs text-subtle-foreground sm:text-end">
              Opened the Assistant with this finding
            </span>
          )}
        </div>
      )}
      {inDismissed && canChange && (
        <div className="col-start-2 flex flex-col items-start gap-1 sm:col-start-auto sm:items-end">
          <Button
            type="button"
            size="sm"
            title="Counts this finding again"
            disabled={busy}
            onClick={onRestore}
          >
            <RotateCcw aria-hidden />
            Restore
          </Button>
        </div>
      )}
    </li>
  );
}
