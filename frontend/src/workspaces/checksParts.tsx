"use client";

import {
  ChevronDown,
  CircleCheck,
  CircleMinus,
  RefreshCw,
  TriangleAlert,
} from "lucide-react";
import type { DisabledCheck } from "../api/score";
import { Badge } from "../components/ui/badge";

import { Button } from "../components/ui/button";
import { cn } from "../lib/utils";
import { ErrorText } from "./parts";

/** The parts the three Checks pages (Staging, Core, Mart) share, so they read as one family. */

export const GRADE_VARIANTS = {
  A: "success",
  B: "success",
  C: "warning",
  D: "danger",
  F: "danger",
} as const;

/** The grades' floors, as the score applies them (an unresolved error caps at C). */
export const gradeOf = (score: number) =>
  score >= 90
    ? "A"
    : score >= 80
      ? "B"
      : score >= 70
        ? "C"
        : score >= 60
          ? "D"
          : "F";

export const SEVERITY_VARIANTS = {
  error: "danger",
  warning: "warning",
  info: "neutral",
} as const;

export const plural = (n: number, one: string, many: string) =>
  `${n} ${n === 1 ? one : many}`;

export const dateTime = (iso: string) =>
  new Date(iso).toLocaleString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });

export const time = (iso: string) =>
  new Date(iso).toLocaleTimeString("en-GB", {
    hour: "2-digit",
    minute: "2-digit",
  });

/** "Up 3", "Down 2" or "No change" since the last run. */
export const deltaText = (delta: number) =>
  delta === 0 ? "No change" : delta > 0 ? `Up ${delta}` : `Down ${-delta}`;

/** What the Run checks button needs of the recalculate mutation. */
export interface Recalculation {
  isPending: boolean;
  isError: boolean;
  error: { message: string } | null;
  mutate: () => void;
}

/** Run checks: scores the Data Warehouse now (owners and editors, in an active Workspace). */
export function RunChecksButton({
  run,
  layerName,
}: {
  run: Recalculation;
  layerName: string;
}) {
  return (
    <Button
      type="button"
      variant="secondary"
      size="sm"
      title={`Runs every check on ${layerName} now`}
      disabled={run.isPending}
      onClick={() => run.mutate()}
    >
      <RefreshCw aria-hidden />
      {run.isPending ? "Running checks…" : "Run checks"}
    </Button>
  );
}

/** A failed Run checks, under the header. */
export function RunError({ run }: { run: Recalculation }) {
  return run.isError ? (
    <ErrorText>Could not run the checks: {run.error?.message}</ErrorText>
  ) : null;
}

/** The strip shown while the latest run failed: the page still shows the run before it. */
export function RunFailedStrip({
  failedAt,
  scoredAt,
}: {
  failedAt: string;
  scoredAt: string;
}) {
  return (
    <div
      role="alert"
      className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-md border border-l-2 border-border border-l-danger bg-danger-subtle px-3 py-2.5 text-sm"
    >
      <TriangleAlert
        aria-hidden
        className="size-4 shrink-0 text-danger-strong"
      />
      <span className="min-w-56 flex-1">
        <b className="font-medium text-danger-strong">The last run failed</b> at{" "}
        {time(failedAt)}. What you see is the result from {time(scoredAt)}. Run
        the checks again.
      </span>
    </div>
  );
}

/**
 * A Layer's score over the last runs: dashed guides at 100 and 80, the latest point filled.
 */
export function Trend({
  runs,
  name,
}: {
  runs: number[];
  /** What was scored, for the chart's text alternative ("Core checks score"). */
  name: string;
}) {
  const low = 60;
  const pad = 6;
  const x = (i: number) =>
    runs.length < 2 ? 50 : pad + (i * (100 - 2 * pad)) / (runs.length - 1);
  const y = (v: number) =>
    pad + ((100 - Math.max(v, low)) * (100 - 2 * pad)) / (100 - low);
  const label =
    runs.length === 0
      ? "No runs yet"
      : `${name} over the last ${plural(runs.length, "run", "runs")}, from ${Math.floor(runs[0] ?? 0)} to ${Math.floor(runs[runs.length - 1] ?? 0)}`;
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

/**
 * The last row of a Checks page's Results: "{n} checks pass", collapsed. Open, it lists each
 * passing check with its group, then the disabled ones with their reason, who and when.
 */
export function PassingChecks({
  passing,
  disabled,
}: {
  passing: { code: string; title: string; group: string }[];
  disabled: DisabledCheck[];
}) {
  const label = plural(passing.length, "check passes", "checks pass");
  return (
    <details
      aria-label={label}
      className="group border-b border-border last:border-b-0"
    >
      <summary className="grid cursor-pointer list-none grid-cols-[1.25rem_minmax(0,1fr)_1rem] items-center gap-x-3 gap-y-1 px-4 py-3 hover:bg-surface sm:grid-cols-[1.25rem_minmax(0,1fr)_auto_1rem] [&::-webkit-details-marker]:hidden">
        <CircleCheck aria-hidden className="size-4 text-success" />
        <span className="font-medium">{label}</span>
        <span className="col-start-2 text-sm text-muted-foreground sm:col-start-auto">
          {disabled.length > 0 ? `${disabled.length} disabled` : ""}
        </span>
        <ChevronDown
          aria-hidden
          className="size-4 text-subtle-foreground transition-transform duration-120 group-open:rotate-180"
        />
      </summary>
      <ul className="border-t border-border bg-surface">
        {passing.map((c) => (
          <li
            key={c.code}
            className="flex items-center gap-3 border-b border-border py-2.5 ps-4 pe-4 text-sm last:border-b-0"
          >
            <CircleCheck aria-hidden className="size-4 shrink-0 text-success" />
            <span className="min-w-0 flex-1">{c.title}</span>
            <span className="text-xs text-subtle-foreground">{c.group}</span>
          </li>
        ))}
        {disabled.map((d) => (
          <li
            key={d.check_code}
            className="grid grid-cols-[1rem_minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1 border-b border-border py-2.5 ps-4 pe-4 text-sm last:border-b-0"
          >
            <CircleMinus
              aria-hidden
              className="size-4 text-subtle-foreground"
            />
            <span className="flex min-w-0 flex-wrap items-center gap-2">
              {d.title}
              <Badge>Disabled</Badge>
            </span>
            <span className="text-xs text-subtle-foreground">{d.category}</span>
            <span className="col-start-2 text-muted-foreground [overflow-wrap:anywhere]">
              {d.reason}
              {d.disabled_by ? ` ${d.disabled_by}, ` : " "}
              {new Date(d.disabled_at).toLocaleDateString("en-GB", {
                day: "numeric",
                month: "short",
                year: "numeric",
              })}
              .
            </span>
          </li>
        ))}
      </ul>
    </details>
  );
}
