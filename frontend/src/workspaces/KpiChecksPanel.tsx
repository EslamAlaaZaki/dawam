"use client";

import { AiButton, useWorkspaceAiOff } from "./WorkspaceAiControls";
import {
  ChevronDown,
  CircleX,
  Gauge,
  MessageCircle,
  Pencil,
  Target,
} from "lucide-react";
import { type ReactNode } from "react";

import {
  useKpiCoverage,
  useLinkableColumns,
  useKpis,
  type KpiCoverageItem,
} from "../api/kpis";
import { useRecalculateScore, useScore, type FailedCheck } from "../api/score";
import { useSourceSystems } from "../api/systems";
import { allows, type Workspace } from "../api/workspaces";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "../components/ui/table";
import { cn } from "../lib/utils";
import { Loading } from "../shell/Loading";
import {
  explainPrompt,
  failedCheckContext,
  type AssistantRequest,
} from "./assistantRequests";
import {
  GRADE_VARIANTS,
  PassingChecks,
  RunChecksButton,
  RunError,
  RunFailedStrip,
  SEVERITY_VARIANTS,
  dateTime,
  gradeOf,
  plural,
} from "./checksParts";
import { AutoLinkButton, AutoLinkStatusBar, useAutoLink } from "./AutoLink";
import { ErrorText, h3Classes, linkClasses, monoClasses } from "./parts";
import type { MappingsTarget } from "./StagingChecksPanel";

type Severity = "error" | "warning" | "info";

interface Check {
  code: string;
  category: string;
  title: string;
  hint: string;
}

/** The checks the KPIs are scored on, in the order they are listed (backend score_checks). */
const CHECKS: Check[] = [
  {
    code: "kpi_links_measure",
    category: "Completeness",
    title: "Every KPI links to at least one measure",
    hint: "Link the KPI to the measures it's computed from, by hand with Edit links or with Auto-link. A KPI the model can't compute needs Core and Mart regenerated with the missing data.",
  },
  {
    code: "kpi_computable",
    category: "Traceability",
    title: "Every linked KPI can be computed from the model",
    hint: "Map the linked columns, so the KPI can be computed. Runs only on KPIs that link a measure.",
  },
  {
    code: "kpi_sql_types",
    category: "Consistency",
    title: "Every KPI's Formula SQL compares columns with values of their type",
    hint: "Compare each column with a value of its own type: a boolean with true or false, a number with a number, a date with a date. Otherwise the KPI fails or gives wrong numbers on the target platform.",
  },
  {
    code: "kpi_has_description",
    category: "Documentation",
    title: "Every KPI has a description",
    hint: "Write the KPI's business definition.",
  },
  {
    code: "kpi_has_owner",
    category: "Documentation",
    title: "Every KPI has an owner",
    hint: "Name the person or team accountable for the KPI.",
  },
];

const SEVERITY_ICONS: Record<Severity, string> = {
  error: "text-danger",
  warning: "text-warning",
  info: "text-subtle-foreground",
};

const STATES = [
  { state: "supported", label: "Supported", bar: "bg-success" },
  { state: "needs_mapping", label: "Needs mapping", bar: "bg-warning" },
  { state: "needs_data", label: "Needs data", bar: "bg-danger" },
  { state: "needs_redesign", label: "Needs redesign", bar: "bg-warning" },
  { state: "not_in_sources", label: "Not in sources", bar: "bg-danger" },
  { state: "not_linked", label: "Not linked", bar: "bg-border-strong" },
] as const;

const countLabel = (n: number, severity: Severity) =>
  severity === "info" ? `${n} info` : plural(n, severity, `${severity}s`);

const rowClasses = "grid items-center gap-x-3 gap-y-1 px-4 py-3";

const cardClasses =
  "flex min-w-0 flex-col gap-2 rounded-pill border border-border bg-surface-raised p-4";

const labelClasses =
  "flex items-center gap-2 text-sm font-medium text-muted-foreground [&_svg]:size-4 [&_svg]:text-subtle-foreground";

/** A check message with its `quoted` names in the mono font. */
const withCode = (message: string) =>
  message.split("`").map((part, i) =>
    i % 2 === 1 ? (
      <code key={i} className={cn(monoClasses, "text-foreground")}>
        {part}
      </code>
    ) : (
      part
    ),
  );

/** The `table.column` names a "Needs mapping" message waits on. */
const unmappedOf = (message: string) =>
  /^Needs mapping: (.*) aren't mapped yet$/.exec(message)?.[1] ?? null;

/**
 * The KPI Checks page, the fourth area of the Checks score: its Checks score, how far the
 * model covers the KPIs (overall and by Source System) and the five rule-based checks. A
 * failing check lists the KPIs at fault; each name opens its side panel. Run checks scores
 * again (owners and editors).
 */
export function KpiChecksPanel({
  workspace,
  onOpenKpi,
  onOpenMappings,
  onOpenSuggestions,
  onAsk,
}: {
  workspace: Workspace;
  /** Opens the KPI in its side panel, in Edit links mode with `links`. */
  onOpenKpi: (kpiId: string, links?: boolean) => void;
  /** Opens a Layer's Mappings with a table and one of its columns. */
  onOpenMappings: (
    layer: "core" | "mart",
    tableId?: string,
    open?: MappingsTarget,
  ) => void;
  /** Opens the KPIs page on its Link suggestions tab. */
  onOpenSuggestions: () => void;
  onAsk: (request: Omit<AssistantRequest, "nonce">) => void;
}) {
  const score = useScore(workspace.id);
  const coverage = useKpiCoverage(workspace.id);
  const kpis = useKpis(workspace.id, { systemId: null, workspaceWide: true });
  const linkable = useLinkableColumns(workspace.id, true);
  const systems = useSourceSystems(workspace.id);
  const run = useRecalculateScore(workspace.id);
  const active = workspace.status !== "archived";
  const canRun = allows(workspace, "dw_schema.edit") && active;
  const canEdit = allows(workspace, "kpi.edit") && active;
  const canAsk = allows(workspace, "assistant.ask") && active;
  const aiOff = useWorkspaceAiOff(workspace.id);
  const auto = useAutoLink(
    workspace.id,
    canEdit,
    linkable.isSuccess && linkable.data.length === 0,
  );

  const header = (
    grade?: keyof typeof GRADE_VARIANTS | null,
    facts?: ReactNode,
  ) => (
    <header className="flex flex-col gap-2 border-b border-border pb-5">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <h3
          id="folder-title"
          className={cn(
            h3Classes,
            "flex flex-wrap items-center gap-x-2 gap-y-1",
          )}
        >
          KPI checks
          {grade && (
            <Badge variant={GRADE_VARIANTS[grade]}>Grade {grade}</Badge>
          )}
        </h3>
        {canRun && <RunChecksButton run={run} layerName="the KPIs" />}
      </div>
      {facts && (
        <p className="text-sm text-muted-foreground tabular-nums">{facts}</p>
      )}
      <RunError run={run} />
      {canEdit && (
        <AutoLinkStatusBar
          auto={auto}
          kpis={kpis.data ?? []}
          onOpenSuggestions={onOpenSuggestions}
        />
      )}
    </header>
  );

  if (score.isPending || coverage.isPending) {
    return <Loading />;
  }
  const disabledCodes = new Set(
    (score.data?.disabled_checks ?? []).map((d) => d.check_code),
  );
  const applicable = CHECKS.filter((c) => !disabledCodes.has(c.code));
  if (score.isError || coverage.isError) {
    const message = score.error?.message ?? coverage.error?.message;
    return (
      <section aria-labelledby="folder-title" className="flex flex-col gap-5">
        {header(null, null)}
        <ErrorText>Could not load the KPI checks: {message}</ErrorText>
      </section>
    );
  }

  const area = score.data.layers.find((l) => l.layer === "kpis");
  const items = coverage.data;
  const total = items.length;
  const value = area?.score ?? null;
  const grade = area?.grade ?? (value === null ? null : gradeOf(value));
  const countOf = (list: KpiCoverageItem[], state: string) =>
    list.filter((k) => k.state === state).length;
  const failedAt = score.data.last_failure_at;

  // A marked KPI's reason and note, and the layer and table of a linkable column by its `table.column`.
  const notes = new Map(
    (kpis.data ?? []).map((k) => [
      k.id,
      k.not_computable
        ? { reason: k.not_computable_reason, note: k.not_computable_note ?? "" }
        : null,
    ]),
  );
  const columnOf = new Map(
    (linkable.data ?? []).map((c) => [`${c.table_name}.${c.column_name}`, c]),
  );

  const failed = score.data.failed_checks.filter((c) => c.layer === "dw");
  const byCode = new Map<string, FailedCheck[]>();
  for (const item of failed) {
    byCode.set(item.check_code, [...(byCode.get(item.check_code) ?? []), item]);
  }
  const failing = applicable.filter((c) => byCode.has(c.code));
  const passing = applicable.filter((c) => !byCode.has(c.code));
  const disabled = score.data.disabled_checks.filter((d) =>
    CHECKS.some((c) => c.code === d.check_code),
  );

  const systemRows = [
    ...(systems.data ?? []).map((s) => ({
      id: s.id as string | null,
      name: s.name,
    })),
    { id: null, name: "Data Warehouse" },
  ];

  return (
    <section aria-labelledby="folder-title" className="flex flex-col gap-6">
      {header(
        grade,
        <>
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
        <RunFailedStrip
          failedAt={failedAt}
          scoredAt={score.data.calculated_at}
        />
      )}

      <div className="grid gap-3 md:grid-cols-2">
        <section aria-labelledby="kpis-score-title" className={cardClasses}>
          <span id="kpis-score-title" className={labelClasses}>
            <Gauge aria-hidden />
            Checks score
          </span>
          <span className="flex items-baseline gap-2 text-3xl font-semibold tabular-nums">
            {value === null ? "Not scored" : Math.floor(value)}
            {value !== null && (
              <small className="text-sm font-normal text-muted-foreground">
                / 100
              </small>
            )}
          </span>
          <p className="text-sm text-muted-foreground">
            The average of the {total} KPIs&apos; own scores. A KPI without
            links scores 40 at most, marked or not: a gap still counts.
          </p>
        </section>
        <section aria-labelledby="coverage-title" className={cardClasses}>
          <span id="coverage-title" className={labelClasses}>
            <Target aria-hidden />
            Coverage
          </span>
          <span className="flex items-baseline gap-2 text-3xl font-semibold tabular-nums">
            {countOf(items, "supported")}
            <small className="text-sm font-normal text-muted-foreground">
              of {total} KPIs supported by the model
            </small>
          </span>
          <div
            role="img"
            aria-label={STATES.map(
              (s) => `${countOf(items, s.state)} ${s.label.toLowerCase()}`,
            ).join(", ")}
            className="flex h-2 overflow-hidden rounded-pill bg-muted"
          >
            {STATES.map((s) => (
              <i
                key={s.state}
                className={cn("block h-full", s.bar)}
                style={{
                  width: `${total === 0 ? 0 : (100 * countOf(items, s.state)) / total}%`,
                }}
              />
            ))}
          </div>
          <span className="flex flex-wrap gap-x-4 gap-y-1 text-sm text-muted-foreground">
            {STATES.map((s) => (
              <span key={s.state} className="inline-flex items-center gap-1.5">
                <i aria-hidden className={cn("size-2 rounded-full", s.bar)} />
                {s.label}{" "}
                <b className="font-medium text-foreground tabular-nums">
                  {countOf(items, s.state)}
                </b>
              </span>
            ))}
          </span>
        </section>
      </div>

      <section
        aria-labelledby="by-system-title"
        className="flex flex-col gap-3"
      >
        <h4
          id="by-system-title"
          className="text-xs font-medium tracking-wide text-subtle-foreground uppercase"
        >
          Coverage by Source System
        </h4>
        <div className="overflow-hidden rounded-pill border border-border">
          <Table aria-labelledby="by-system-title">
            <TableHeader>
              <TableRow>
                <TableHead>Source System</TableHead>
                {STATES.map((s) => (
                  <TableHead key={s.state} className="text-end">
                    {s.label}
                  </TableHead>
                ))}
                <TableHead className="text-end">KPIs</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {systemRows.map((row) => {
                const mine = items.filter((k) => k.source_system_id === row.id);
                return (
                  <TableRow key={row.id ?? "dw"}>
                    <TableCell>{row.name}</TableCell>
                    {STATES.map((s) => (
                      <TableCell key={s.state} className="text-end">
                        {countOf(mine, s.state)}
                      </TableCell>
                    ))}
                    <TableCell className="text-end">{mine.length}</TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      </section>

      <section aria-labelledby="checks-title" className="flex flex-col gap-3">
        <div className="flex flex-col gap-1">
          <h4
            id="checks-title"
            className="text-xs font-medium tracking-wide text-subtle-foreground uppercase"
          >
            Results
          </h4>
          <p className="text-sm text-muted-foreground tabular-nums">
            {failing.length > 0
              ? `${failing.length} of ${applicable.length} checks fail.`
              : `All ${applicable.length} checks pass.`}
          </p>
        </div>
        <div className="flex flex-col overflow-hidden rounded-pill border border-border bg-surface-raised">
          {failing.map((check) => {
            const list = byCode.get(check.code) ?? [];
            const severity = (list[0]?.severity ?? "warning") as Severity;
            return (
              <details
                key={check.code}
                open={list.length < 10}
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
                    className={cn("size-4", SEVERITY_ICONS[severity])}
                  />
                  <span className="flex min-w-0 flex-col gap-0.5">
                    <span className="text-xs text-subtle-foreground">
                      {check.category}
                    </span>
                    <span className="font-medium">{check.title}</span>
                  </span>
                  <span className="col-start-2 sm:col-start-auto">
                    <Badge variant={SEVERITY_VARIANTS[severity]} dot>
                      {countLabel(list.length, severity)}
                    </Badge>
                  </span>
                  <ChevronDown
                    aria-hidden
                    className="size-4 text-subtle-foreground transition-transform duration-120 group-open:rotate-180"
                  />
                </summary>
                <div className="border-t border-border bg-surface">
                  <p className="py-2.5 ps-4 pe-4 text-sm text-muted-foreground sm:ps-12">
                    {check.hint}
                  </p>
                  <ul>
                    {list.map((item) => {
                      const unmapped = unmappedOf(item.message);
                      const note = notes.get(item.object_id);
                      const target = unmapped
                        ?.split(", ")
                        .map((name) => columnOf.get(name))
                        .find(Boolean);
                      return (
                        <li
                          key={`${item.check_code}:${item.object_id}`}
                          className="grid grid-cols-1 items-start gap-x-4 gap-y-1 border-t border-border bg-surface-raised py-2.5 ps-4 pe-4 sm:grid-cols-[minmax(0,1fr)_auto] sm:ps-12"
                        >
                          <a
                            href={`?${new URLSearchParams({ folder: "dw/kpis", kpi: item.object_id })}`}
                            onClick={(event) => {
                              event.preventDefault();
                              onOpenKpi(item.object_id);
                            }}
                            className={cn(linkClasses, "w-fit")}
                          >
                            {item.object_name}
                          </a>
                          <span className="flex flex-wrap items-center gap-1 sm:row-span-2 sm:col-start-2 sm:row-start-1 sm:justify-end">
                            {canAsk && (
                              <AiButton
                      off={aiOff}
                                type="button"
                                size="sm"
                                title="Asks the Assistant why this check failed"
                                onClick={() =>
                                  onAsk({
                                    prompt: explainPrompt(item),
                                    context: failedCheckContext(item),
                                  })
                                }
                              >
                                <MessageCircle aria-hidden />
                                Explain
                              </AiButton>
                            )}
                            {check.code === "kpi_links_measure" && canEdit && (
                              <Button
                                type="button"
                                size="sm"
                                title="Opens the KPI's side panel in Edit links"
                                onClick={() => onOpenKpi(item.object_id, true)}
                              >
                                <Pencil aria-hidden />
                                Edit links
                              </Button>
                            )}
                            {check.code === "kpi_links_measure" && canEdit && (
                              <AutoLinkButton
                                auto={auto}
                                kpiId={item.object_id}
                                size="sm"
                                onOpenSuggestions={onOpenSuggestions}
                              />
                            )}
                            {check.code === "kpi_sql_types" && canEdit && (
                              <Button
                                type="button"
                                size="sm"
                                title="Opens the KPI's side panel"
                                onClick={() => onOpenKpi(item.object_id)}
                              >
                                <Pencil aria-hidden />
                                Edit KPI
                              </Button>
                            )}
                            {check.code === "kpi_computable" && canEdit && (
                              <Button
                                type="button"
                                size="sm"
                                title="Opens the Mappings of the layer holding the column"
                                onClick={() =>
                                  onOpenMappings(
                                    target?.layer ?? "core",
                                    target?.table_id,
                                    target
                                      ? { column: target.dw_column_id }
                                      : undefined,
                                  )
                                }
                              >
                                <Pencil aria-hidden />
                                Open Mappings
                              </Button>
                            )}
                          </span>
                          <span className="text-sm [overflow-wrap:anywhere] text-muted-foreground">
                            {check.code === "kpi_sql_types" ? (
                              withCode(item.message)
                            ) : unmapped ? (
                              <>
                                Needs mapping:{" "}
                                <span className={monoClasses}>{unmapped}</span>{" "}
                                aren&apos;t mapped yet.
                              </>
                            ) : note !== undefined && note !== null ? (
                              `Marked: ${note.reason === "needs_redesign" ? "needs a redesign" : "not in sources"}.${note.note ? ` ${note.note}.` : ""}`
                            ) : check.code === "kpi_links_measure" ? (
                              "Not linked to any measure."
                            ) : (
                              item.message
                            )}
                          </span>
                        </li>
                      );
                    })}
                  </ul>
                </div>
              </details>
            );
          })}
          {passing.length + disabled.length > 0 && (
            <PassingChecks
              passing={passing.map((c) => ({ ...c, group: c.category }))}
              disabled={disabled}
            />
          )}
        </div>
      </section>
    </section>
  );
}
