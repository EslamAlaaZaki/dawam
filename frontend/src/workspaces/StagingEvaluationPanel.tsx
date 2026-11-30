"use client";

import {
  ArrowRight,
  ChevronDown,
  CircleCheck,
  CircleX,
  Gauge,
  Pencil,
  RefreshCw,
  TriangleAlert,
} from "lucide-react";
import type { ReactNode } from "react";

import {
  useRecalculateScore,
  useScore,
  useScoreHistory,
  type FailedCheck,
} from "../api/score";
import { useStagingMappings, type StagingMappingTable } from "../api/mappings";
import { allows, type Workspace } from "../api/workspaces";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { cn } from "../lib/utils";
import { Loading } from "../shell/Loading";
import { FixImpacts } from "./FixImpacts";
import { EmptyState, ErrorText, h3Classes, monoClasses } from "./parts";
import { openFlags } from "./stagingReview";
import { misfit } from "./stagingTypeFit";

const GRADE_VARIANTS = {
  A: "success",
  B: "success",
  C: "warning",
  D: "danger",
  F: "danger",
} as const;

/** The grades' floors, as the score applies them (an unresolved error caps at C). */
const gradeOf = (score: number) =>
  score >= 90
    ? "A"
    : score >= 80
      ? "B"
      : score >= 70
        ? "C"
        : score >= 60
          ? "D"
          : "F";

const WEIGHTS = { error: 10, warning: 3, info: 1 } as const;
const SEVERITY_VARIANTS = {
  error: "danger",
  warning: "warning",
  info: "neutral",
} as const;

type Fix = "rename" | "review" | "drop" | "edit" | null;

/** The five checks Staging is scored on, in the order they are listed when all pass. */
const CHECKS: {
  code: string;
  title: string;
  category: string;
  severity: "error" | "warning";
  note?: string;
  hint: string;
  fix: Fix;
  impacts?: boolean;
}[] = [
  {
    code: "naming_conventions",
    title: "Naming conventions respected",
    category: "Consistency",
    severity: "warning",
    hint: "Rename the table or column on Staging Mappings: stg_ prefix, lower case, within the platform's byte limit.",
    fix: "rename",
  },
  {
    code: "mapping_parses",
    title: "Generated mapping SQL is valid",
    category: "Traceability",
    severity: "error",
    hint: "DAWAM writes this SQL; nobody edits it by hand, so a failure here is a DAWAM bug. Report it to your DAWAM administrator with the column name.",
    fix: null,
  },
  {
    code: "no_source_removed_inputs",
    title: "No mapping references a column flagged source_removed",
    category: "Traceability",
    severity: "warning",
    note: " in Staging",
    hint: "The column is gone from the latest Snapshot. Fix what reads it in Core and Mart (Fix impacts), then drop it from Staging.",
    fix: "drop",
    impacts: true,
  },
  {
    code: "review_flags_resolved",
    title:
      "Generated names and type translations flagged for review are resolved",
    category: "Traceability",
    severity: "warning",
    hint: "Check the flagged name or type on Staging Mappings: set your own, or keep the generated one. Either resolves the flag.",
    fix: "review",
  },
  {
    code: "types_hold_source",
    title: "Staging types can hold the source values",
    category: "Traceability",
    severity: "error",
    hint: "Pick a Staging type that can hold every source value: the same family and at least the source's size, or keep the generated type.",
    fix: "edit",
  },
];

const FIX_LABELS: Record<Exclude<Fix, null>, string> = {
  rename: "Rename in Mappings",
  review: "Review in Mappings",
  drop: "Drop in Mappings",
  edit: "Edit in Mappings",
};

const plural = (n: number, one: string, many: string) =>
  `${n} ${n === 1 ? one : many}`;

const dateTime = (iso: string) =>
  new Date(iso).toLocaleString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });

const time = (iso: string) =>
  new Date(iso).toLocaleTimeString("en-GB", {
    hour: "2-digit",
    minute: "2-digit",
  });

/** What a fix button opens in Mappings: a column's Edit dialog, or the table's Rename. */
export type MappingsTarget = { column?: string; rename?: boolean };

/**
 * The first object of a failed table the fix opens, found in the Mappings: the table's own
 * name or flag first, then the first column with the issue. A check is scored per table, so
 * its message lists every object; the page opens one at a time.
 */
function fixTarget(
  code: string,
  table: StagingMappingTable | undefined,
): { target: MappingsTarget; edited: boolean } | null {
  if (!table) {
    return null;
  }
  if (code === "naming_conventions") {
    if (table.naming_violations.length > 0) {
      return {
        target: { rename: true },
        edited: table.edited_fields.length > 0,
      };
    }
    const column = table.columns.find((c) => c.naming_violations.length > 0);
    return column
      ? {
          target: { column: column.column_id },
          edited: column.edited_fields.length > 0,
        }
      : null;
  }
  if (code === "review_flags_resolved") {
    if (openFlags(table).length > 0) {
      return {
        target: { rename: true },
        edited: table.edited_fields.length > 0,
      };
    }
    const column = table.columns.find((c) => openFlags(c).length > 0);
    return column
      ? {
          target: { column: column.column_id },
          edited: column.edited_fields.length > 0,
        }
      : null;
  }
  if (code === "types_hold_source") {
    const column = table.columns.find(
      (c) =>
        c.mapping_type !== "hashed" &&
        c.source_type &&
        misfit(c.source_type, c.data_type),
    );
    return column
      ? {
          target: { column: column.column_id },
          edited: column.edited_fields.length > 0,
        }
      : null;
  }
  return null;
}

/**
 * The Staging Layer's Evaluation page: its score (kept apart from the Data Warehouse score),
 * the trend, and the five checks it is scored on, each failing one with the objects at fault
 * and a button that opens Mappings ready to fix it. A scoring run that failed is shown, with
 * a retry for owners and editors.
 */
export function StagingEvaluationPanel({
  workspace,
  onOpenMappings,
}: {
  workspace: Workspace;
  /** Opens Staging Mappings, with a table and a column (or its Rename) ready to fix. */
  onOpenMappings: (tableId?: string, open?: MappingsTarget) => void;
}) {
  const score = useScore(workspace.id);
  const history = useScoreHistory(workspace.id);
  const mappings = useStagingMappings(workspace.id);
  const retry = useRecalculateScore(workspace.id);
  const canFix = allows(workspace, "dw_schema.edit");
  const canImpacts =
    allows(workspace, "change_set.review") && workspace.status !== "archived";

  const header = (
    grade?: keyof typeof GRADE_VARIANTS | null,
    facts?: ReactNode,
  ) => (
    <header className="flex flex-col gap-2 border-b border-border pb-5">
      <h3
        id="folder-title"
        className={cn(h3Classes, "flex flex-wrap items-center gap-x-2 gap-y-1")}
      >
        Staging evaluation
        {grade && <Badge variant={GRADE_VARIANTS[grade]}>Grade {grade}</Badge>}
      </h3>
      <p className="max-w-prose text-sm text-muted-foreground">
        Staging is scored on naming and traceability only. Its score is kept
        apart from the Data Warehouse score, and the Layer has no approval gate.
      </p>
      {facts && (
        <p className="text-sm text-muted-foreground tabular-nums">{facts}</p>
      )}
    </header>
  );

  if (score.isPending || history.isPending || mappings.isPending) {
    return <Loading />;
  }
  if (score.isError) {
    return (
      <section aria-labelledby="folder-title" className="flex flex-col gap-5">
        {header()}
        <ErrorText>Could not load the score: {score.error.message}</ErrorText>
      </section>
    );
  }
  const layer = score.data.layers.find((l) => l.layer === "staging");
  if (!layer?.scored || layer.score == null) {
    return (
      <section aria-labelledby="folder-title" className="flex flex-col gap-5">
        {header()}
        <EmptyState title="Not scored">
          Staging has no tables yet. Generate the Staging Layer on the Mappings
          page; it is scored as soon as it exists.
          <span className="mt-3 block">
            <Button type="button" onClick={() => onOpenMappings()}>
              Open Mappings
              <ArrowRight aria-hidden />
            </Button>
          </span>
        </EmptyState>
      </section>
    );
  }

  const value = layer.score;
  const grade = layer.grade ?? gradeOf(value);
  const failed = score.data.failed_checks.filter((c) => c.layer === "staging");
  const errors = failed.filter((c) => c.severity === "error").length;
  const capped = errors > 0 && grade !== gradeOf(value);
  const runs = (history.data ?? []).flatMap((run) => {
    const s = run.layers.find((l) => l.layer === "staging")?.score;
    return s == null ? [] : [s];
  });
  const previous = runs.length > 1 ? runs[runs.length - 2] : undefined;
  const delta = previous === undefined ? null : Math.round(value - previous);
  const tableCount = layer.table_count;
  const columnCount = mappings.data?.totals.columns;
  const failedAt = score.data.last_failure_at;
  const tablesById = new Map<string, StagingMappingTable>(
    (mappings.data?.tables ?? []).map((t) => [t.table_id, t]),
  );

  const rows = CHECKS.map((check) => ({
    check,
    items: failed.filter((f) => f.check_code === check.code),
  })).sort(
    (a, b) =>
      (b.items.length ? WEIGHTS[b.check.severity] : 0) -
      (a.items.length ? WEIGHTS[a.check.severity] : 0),
  );
  const failing = rows.filter((r) => r.items.length > 0).length;
  const issueTables = new Set(failed.map((f) => f.table_id)).size;

  return (
    <section aria-labelledby="folder-title" className="flex flex-col gap-6">
      {header(
        grade,
        <>
          {plural(tableCount, "table", "tables")}
          {columnCount !== undefined &&
            ` · ${plural(columnCount, "column", "columns")}`}{" "}
          · 4 checks ·{" "}
          <span className="inline-flex items-center gap-1.5">
            <i
              aria-hidden
              className={cn(
                "size-1.5 rounded-full",
                failedAt ? "bg-danger" : "bg-success",
              )}
            />
            Scored {dateTime(score.data.calculated_at)}
            {failedAt ? "" : ", updates after every change"}
          </span>
        </>,
      )}

      {failedAt && (
        <div
          role="alert"
          className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-md border border-l-2 border-border border-l-danger bg-danger-subtle px-3 py-2.5 text-sm"
        >
          <TriangleAlert
            aria-hidden
            className="size-4 shrink-0 text-danger-strong"
          />
          <span className="min-w-56 flex-1">
            <b className="font-medium text-danger-strong">
              The last scoring run failed
            </b>{" "}
            at {time(failedAt)}. What you see is the score from{" "}
            {time(score.data.calculated_at)}.
            {retry.isError && <ErrorText>{retry.error.message}</ErrorText>}
          </span>
          {canFix && (
            <Button
              type="button"
              size="sm"
              disabled={retry.isPending}
              onClick={() => retry.mutate()}
            >
              <RefreshCw aria-hidden />
              Retry scoring
            </Button>
          )}
        </div>
      )}

      <section
        aria-labelledby="score-title"
        className="grid items-center gap-x-8 gap-y-4 rounded-pill border border-border bg-surface-raised p-4 md:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)]"
      >
        <div className="flex min-w-0 flex-col gap-2">
          <span
            id="score-title"
            className="flex items-center gap-2 text-sm font-medium text-muted-foreground [&_svg]:size-4 [&_svg]:text-subtle-foreground"
          >
            <Gauge aria-hidden />
            Staging score
          </span>
          <span className="flex items-baseline gap-2 text-3xl font-semibold tabular-nums">
            {Math.round(value)}
            <small className="text-sm font-normal text-muted-foreground">
              / 100
            </small>
          </span>
          <p className="text-sm text-muted-foreground">
            {capped ? (
              <>
                <b className="font-medium text-foreground">Capped at grade C</b>{" "}
                while {errors} {errors === 1 ? "error is" : "errors are"}{" "}
                unresolved. The score alone would be grade {gradeOf(value)}.
              </>
            ) : (
              <>
                {delta === null
                  ? ""
                  : `${delta === 0 ? "No change" : delta > 0 ? `Up ${delta}` : `Down ${-delta}`} since the last run. `}
                Not part of the Data Warehouse score.
              </>
            )}
          </p>
        </div>
        <Trend runs={runs} />
      </section>

      <section aria-labelledby="checks-title" className="flex flex-col gap-3">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h4
            id="checks-title"
            className="text-xs font-medium tracking-wide text-subtle-foreground uppercase"
          >
            Checks
          </h4>
          <span className="text-sm text-muted-foreground tabular-nums">
            {failed.length > 0
              ? `${failing} of 5 failing · ${plural(failed.length, "issue", "issues")} on ${plural(issueTables, "table", "tables")}`
              : `All 4 pass on all ${tableCount} tables`}
          </span>
        </div>
        <div className="flex flex-col overflow-hidden rounded-pill border border-border bg-surface-raised">
          {rows.map(({ check, items }) => (
            <CheckRow
              key={check.code}
              check={check}
              items={items}
              tableCount={tableCount}
              tables={tablesById}
              canImpacts={canImpacts}
              workspace={workspace}
              onOpenMappings={onOpenMappings}
            />
          ))}
        </div>
      </section>
    </section>
  );
}

const meta = (check: (typeof CHECKS)[number]) =>
  `${check.category} · ${check.severity === "error" ? "Error" : "Warning"}${check.note ?? ""}`;

function CheckRow({
  check,
  items,
  tableCount,
  tables,
  canImpacts,
  workspace,
  onOpenMappings,
}: {
  check: (typeof CHECKS)[number];
  items: FailedCheck[];
  tableCount: number;
  tables: Map<string, StagingMappingTable>;
  canImpacts: boolean;
  workspace: Workspace;
  onOpenMappings: (tableId?: string, open?: MappingsTarget) => void;
}) {
  const rowClasses = "grid items-center gap-x-3 gap-y-1 px-4 py-3";
  const title = (
    <span className="flex min-w-0 flex-col gap-0.5">
      <span className="font-medium">{check.title}</span>
      <span className="text-xs text-subtle-foreground">{meta(check)}</span>
    </span>
  );
  if (items.length === 0) {
    return (
      <div
        role="group"
        aria-label={check.title}
        className={cn(
          rowClasses,
          "grid-cols-[1.25rem_minmax(0,1fr)] border-b border-border last:border-b-0 sm:grid-cols-[1.25rem_minmax(0,1fr)_auto]",
        )}
      >
        <CircleCheck aria-hidden className="size-4 text-success" />
        {title}
        <span className="col-start-2 text-sm text-muted-foreground sm:col-start-auto">
          All {tableCount} tables pass
        </span>
      </div>
    );
  }
  const severity = items[0]?.severity ?? check.severity;
  const bad = new Set(items.map((f) => f.table_id)).size;
  return (
    <details
      open
      aria-label={check.title}
      className="group border-b border-border last:border-b-0"
    >
      <summary
        className={cn(
          rowClasses,
          "cursor-pointer list-none grid-cols-[1.25rem_minmax(0,1fr)_1rem] hover:bg-surface sm:grid-cols-[1.25rem_minmax(0,1fr)_auto_1rem] [&::-webkit-details-marker]:hidden",
        )}
      >
        <CircleX
          aria-hidden
          className={cn(
            "size-4",
            severity === "error" ? "text-danger" : "text-warning",
          )}
        />
        {title}
        <span className="col-start-2 flex items-center gap-2 text-sm whitespace-nowrap text-muted-foreground sm:col-start-auto">
          <Badge
            variant={
              SEVERITY_VARIANTS[severity as keyof typeof SEVERITY_VARIANTS]
            }
            dot
          >
            {plural(items.length, "issue", "issues")}
          </Badge>
          {tableCount - bad} of {tableCount} tables pass
        </span>
        <ChevronDown
          aria-hidden
          className="size-4 text-subtle-foreground transition-transform duration-120 group-open:rotate-180"
        />
      </summary>
      <div className="border-t border-border bg-surface">
        <div className="flex flex-wrap items-center gap-2 py-2.5 ps-4 pe-4 text-sm text-muted-foreground sm:ps-12">
          <span>{check.hint}</span>
          {check.impacts && canImpacts && <FixImpacts workspace={workspace} />}
        </div>
        <ul>
          {items.map((item) => {
            const found = fixTarget(check.code, tables.get(item.table_id));
            return (
              <li
                key={item.object_id}
                className="grid grid-cols-1 items-start gap-x-4 gap-y-1 border-t border-border bg-surface-raised py-2.5 ps-4 pe-4 sm:grid-cols-[minmax(0,1fr)_auto] sm:ps-12"
              >
                <span className="flex flex-wrap items-center gap-2">
                  <span className={cn(monoClasses, "break-all")}>
                    {item.object_name}
                  </span>
                  {found?.edited && <Badge>Edited by you</Badge>}
                </span>
                <span className="flex flex-wrap gap-1 sm:row-span-2 sm:col-start-2 sm:row-start-1 sm:justify-end">
                  {check.fix ? (
                    <Button
                      type="button"
                      size="sm"
                      title="Opens Staging Mappings with this ready to fix"
                      onClick={() =>
                        check.fix === "drop"
                          ? onOpenMappings()
                          : onOpenMappings(item.table_id, found?.target)
                      }
                    >
                      <Pencil aria-hidden />
                      {FIX_LABELS[check.fix]}
                    </Button>
                  ) : (
                    <span className="text-xs text-muted-foreground">
                      Not fixable here
                    </span>
                  )}
                </span>
                <span className="text-sm [overflow-wrap:anywhere] text-muted-foreground">
                  {item.message}
                </span>
              </li>
            );
          })}
        </ul>
      </div>
    </details>
  );
}

/** The Staging score of the last runs: dashed guides at 100 and 80, the latest point filled. */
function Trend({ runs }: { runs: number[] }) {
  const low = 60;
  const pad = 6;
  const x = (i: number) =>
    runs.length < 2 ? 50 : pad + (i * (100 - 2 * pad)) / (runs.length - 1);
  const y = (v: number) =>
    pad + ((100 - Math.max(v, low)) * (100 - 2 * pad)) / (100 - low);
  const label =
    runs.length === 0
      ? "No runs yet"
      : `Staging score over the last ${plural(runs.length, "run", "runs")}, from ${Math.round(runs[0] ?? 0)} to ${Math.round(runs[runs.length - 1] ?? 0)}`;
  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      <div role="img" aria-label={label} className="relative h-16">
        <svg
          aria-hidden
          viewBox="0 0 100 100"
          preserveAspectRatio="none"
          className="absolute inset-0 size-full overflow-visible"
        >
          {[100, 80].map((v) => (
            <line
              key={v}
              x1="0"
              x2="100"
              y1={y(v)}
              y2={y(v)}
              strokeDasharray="2 3"
              vectorEffect="non-scaling-stroke"
              className="stroke-border"
            />
          ))}
          {runs.length > 1 && (
            <polyline
              points={runs.map((v, i) => `${x(i)},${y(v)}`).join(" ")}
              fill="none"
              strokeWidth="2"
              strokeLinejoin="round"
              strokeLinecap="round"
              vectorEffect="non-scaling-stroke"
              className="stroke-primary"
            />
          )}
        </svg>
        {runs.map((v, i) => (
          <i
            key={i}
            aria-hidden
            style={{ left: `${x(i)}%`, top: `${y(v)}%` }}
            className={cn(
              "absolute -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-primary",
              i === runs.length - 1
                ? "size-2 bg-primary"
                : "size-1.5 bg-surface-raised",
            )}
          />
        ))}
      </div>
      <div className="flex justify-between text-xs text-subtle-foreground tabular-nums">
        <span>{runs.length} runs ago</span>
        <span>Latest run</span>
      </div>
    </div>
  );
}
