"use client";

import { ArrowRight, CircleCheck, Gauge, Target, type LucideIcon } from "lucide-react";
import { Fragment, useId, type ComponentProps, type ReactNode } from "react";

import type { AiReview, AiReviewArea } from "../api/aiReview";
import type { KpiList } from "../api/kpis";
import type { FailedCheck, Score } from "../api/score";
import { Badge } from "../components/ui/badge";
import { Table } from "../components/ui/table";
import { cn } from "../lib/utils";
import { GRADE_VARIANTS, SEVERITY_VARIANTS, plural } from "./checksParts";
import { monoClasses } from "./parts";

export function SummaryTitle({
  title,
  description,
  actions,
}: {
  title: ReactNode;
  description?: string;
  actions?: ReactNode;
}) {
  return (
    <header className="flex flex-wrap items-start justify-between gap-3 border-b border-border pb-4">
      <div className="min-w-0 flex-1">
        <h2 id="folder-title" className="flex flex-wrap items-baseline gap-x-2 text-lg leading-6 font-semibold break-words">
          {title}
        </h2>
        {description && <p className="mt-0.5 text-muted-foreground">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </header>
  );
}

export interface SummaryDestination {
  folder: string;
  label: string;
  onOpen: () => void;
  tab?: string;
}

/** Keep a real folder href for keyboard and new-tab navigation. Hand regular clicks to select. */
export function SummaryLink({
  to,
  className,
  children,
  ...props
}: Omit<ComponentProps<"a">, "href" | "onClick"> & { to: SummaryDestination }) {
  const { folder, tab, onOpen, label } = to;
  return (
    <a
      {...props}
      href={`?${new URLSearchParams({ folder, ...(tab ? { tab } : {}) })}`}
      onClick={(event) => {
        event.stopPropagation();
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        onOpen();
      }}
      className={className ?? "inline-flex items-center gap-1 whitespace-nowrap text-xs font-medium text-subtle-foreground hover:text-primary [&_svg]:size-3.5"}
    >
      {children ?? <>{label}<ArrowRight aria-hidden /></>}
    </a>
  );
}

const SUMMARY_COLUMNS = { 3: "lg:grid-cols-3", 4: "lg:grid-cols-4", 5: "lg:grid-cols-5" };

export function SummaryGrid({ children, columns = 4 }: { children: ReactNode; columns?: 3 | 4 | 5 }) {
  return (
    <div className={cn("grid grid-cols-1 gap-3 sm:grid-cols-2", SUMMARY_COLUMNS[columns])}>
      {children}
    </div>
  );
}

export function NumberCard({
  title,
  icon: Icon,
  to,
  children,
}: {
  title: string;
  icon: LucideIcon;
  to?: SummaryDestination;
  children: ReactNode;
}) {
  const classes = "flex min-w-0 flex-col gap-2.5 rounded-pill border border-border bg-surface-raised p-4";
  const content = (
    <>
      <span className="flex flex-wrap items-center justify-between gap-2">
        <span className="flex items-center gap-2 text-sm font-medium text-muted-foreground">
          <Icon aria-hidden className="size-4 shrink-0 text-subtle-foreground" />
          {title}
        </span>
        <span className="inline-flex items-center gap-1 whitespace-nowrap text-xs font-medium text-subtle-foreground group-hover:text-primary">
          {to?.label ?? "Checks"}<ArrowRight aria-hidden className="size-3.5" />
        </span>
      </span>
      {children}
    </>
  );
  return to ? (
    <SummaryLink
      to={to}
      aria-label={`${title}. Open ${to.label}`}
      className={cn(classes, "group text-foreground hover:border-border-strong hover:bg-surface")}
    >
      {content}
    </SummaryLink>
  ) : (
    <section aria-label={title} className={classes}>{content}</section>
  );
}

export const summaryNoteClasses = "text-sm text-muted-foreground tabular-nums";
export const countText = (value: number) => value.toLocaleString();

export function Big({ value, unit }: { value: string | number; unit?: string }) {
  return (
    <span className="flex items-baseline gap-2 text-2xl leading-8 font-semibold tabular-nums">
      {typeof value === "number" ? countText(value) : value}
      {unit && <small className="text-base font-normal text-muted-foreground">{unit}</small>}
    </span>
  );
}

export function Bar({ percent }: { percent: number }) {
  return (
    <span aria-hidden className="block h-1.5 overflow-hidden rounded-full bg-muted">
      <span className="block h-full rounded-full bg-primary" style={{ width: `${Math.min(100, Math.max(0, percent))}%` }} />
    </span>
  );
}

export function SplitBar({ reviewed, toReview }: { reviewed: number; toReview: number }) {
  if (reviewed + toReview === 0) return <Bar percent={0} />;
  return (
    <span aria-hidden className="flex h-1.5 gap-1">
      {reviewed > 0 && <span className="rounded-full bg-success" style={{ flex: reviewed }} />}
      {toReview > 0 && <span className="rounded-full bg-warning" style={{ flex: toReview }} />}
    </span>
  );
}

export function Section({
  id,
  title,
  action,
  children,
}: {
  id: string;
  title: string;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section aria-labelledby={id} className="flex min-w-0 flex-col gap-2.5">
      <div className="flex items-center justify-between gap-2">
        <h3 id={id} className="text-xs leading-4 font-medium tracking-wide text-subtle-foreground uppercase">
          {title}
        </h3>
        {action}
      </div>
      {children}
    </section>
  );
}

export function SummaryTable({ labelledBy, children }: { labelledBy: string; children: ReactNode }) {
  return (
    <div className="overflow-hidden rounded-pill border border-border">
      <Table aria-labelledby={labelledBy} className="[&_th]:h-9 [&_td]:h-11">{children}</Table>
    </div>
  );
}

export type CheckArea = AiReviewArea;

export const LAYERS = ["staging", "core", "mart"] as const;
export const CHECK_AREAS = ["kpis", ...LAYERS] as const;
export const AREA_NAMES = { kpis: "KPIs", staging: "Staging", core: "Core", mart: "Mart" };
export const checksFolder = (area: CheckArea) => `dw/${area}/checks`;
export const checkArea = (check: FailedCheck): CheckArea => check.layer === "dw" ? "kpis" : check.layer;

export function layerScore(score: Score | undefined, area: CheckArea) {
  const layer = score?.layers.find((item) => item.layer === area);
  return layer?.scored ? layer : undefined;
}

type GradedScore = Pick<Score, "score" | "grade">;

export function Grade({ grade, full = false }: { grade: Score["grade"]; full?: boolean }) {
  return grade && <Badge variant={GRADE_VARIANTS[grade]}>{full ? `Grade ${grade}` : grade}</Badge>;
}

export function ScoreValue({ score }: { score: GradedScore | undefined }) {
  if (score?.score == null) return <span className="text-md font-medium text-muted-foreground">Not scored</span>;
  return (
    <span className="flex flex-wrap items-center gap-3">
      <Big value={Math.floor(score.score)} unit="/ 100" />
      <Grade grade={score.grade} full />
    </span>
  );
}

const CHECK_SEVERITIES = {
  error: { label: "Error", one: "error", many: "errors", rank: 0 },
  warning: { label: "Warning", one: "warning", many: "warnings", rank: 1 },
  info: { label: "Info", one: "info", many: "info", rank: 2 },
} as const;

const AI_SEVERITIES = {
  high: { label: "High", variant: "danger", rank: 0 },
  medium: { label: "Medium", variant: "warning", rank: 1 },
  low: { label: "Low", variant: "neutral", rank: 2 },
} as const;

export function ChecksCard({ to, score, failed }: {
  to: SummaryDestination;
  score: GradedScore | undefined;
  failed: FailedCheck[];
}) {
  return (
    <NumberCard title="Checks score" icon={Gauge} to={to}>
      <ScoreValue score={score} />
      {failed.length > 0 && (
        <span className="flex flex-wrap gap-1.5">
          {(Object.keys(CHECK_SEVERITIES) as FailedCheck["severity"][]).map((severity) => {
            const count = failed.filter((check) => check.severity === severity).length;
            const { one, many } = CHECK_SEVERITIES[severity];
            return count > 0 && <Badge key={severity} variant={SEVERITY_VARIANTS[severity]} dot>{plural(count, one, many)}</Badge>;
          })}
        </span>
      )}
    </NumberCard>
  );
}

function AiMark() {
  return <span aria-hidden className="text-primary">✦</span>;
}

export function AiReviewCard({ to, review, pending = false, error = false }: {
  to: SummaryDestination;
  review: AiReview | undefined;
  pending?: boolean;
  error?: boolean;
}) {
  const open = review?.findings.filter((finding) => !finding.dismissed) ?? [];
  const high = open.filter((finding) => finding.severity === "high").length;
  return (
    <NumberCard title="AI review" icon={CircleCheck} to={to}>
      {review ? (
        <>
          <ScoreValue score={review} />
          <span className="flex flex-wrap gap-1.5">
            <Badge variant={open.length > 0 ? "warning" : "neutral"} dot>{plural(open.length, "open finding", "open findings")}</Badge>
            {high > 0 && <Badge variant="danger" dot>{high} high</Badge>}
          </span>
          <span className={summaryNoteClasses}>
            <AiMark /> Last review{" "}
            <time dateTime={review.created_at}>
              {new Date(review.created_at).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" })}
            </time>
          </span>
        </>
      ) : (
        <span className={summaryNoteClasses}>
          {pending ? "Loading AI review…" : error ? "Could not load AI reviews." : "No AI review yet"}
        </span>
      )}
    </NumberCard>
  );
}

export const acceptedKpis = (data: KpiList) =>
  data.kpis.filter((kpi) => kpi.review_state === "live" || kpi.review_state === "accepted").length;

export function KpiCard({ to, data }: { to: SummaryDestination; data: KpiList | undefined }) {
  const suggested = data && data.kpis.filter((kpi) => kpi.review_state === "suggested").length + data.ruleSuggestions.length;
  return (
    <NumberCard title="KPIs" icon={Target} to={to}>
      <Big value={data ? acceptedKpis(data) : "—"} unit="accepted" />
      {suggested !== undefined && <span className={summaryNoteClasses}>{countText(suggested)} suggested</span>}
    </NumberCard>
  );
}

export interface AttentionItem {
  key: string;
  label: string;
  variant: "danger" | "warning" | "neutral";
  rank: number;
  text: ReactNode;
  where: ReactNode;
  to: SummaryDestination;
}

function findingText(text: string, object: string | null) {
  if (!object) return text;
  const name = <span className={monoClasses}>{object}</span>;
  const parts = text.split(object);
  if (parts.length === 1) return <>{text.replace(/\.$/, "")}: {name}</>;
  return parts.map((part, index) => (
    <Fragment key={index}>{index > 0 && name}{part}</Fragment>
  ));
}

/** The Checks pages own the fixes, while review findings open the AI review page. */
export function warehouseAttention(
  failed: FailedCheck[],
  review: AiReview | undefined,
  onOpen: (folder: string) => void,
  area?: CheckArea,
): AttentionItem[] {
  const checks = failed.map((check) => {
    const checkLayer = checkArea(check);
    const folder = checksFolder(checkLayer);
    const { label, rank } = CHECK_SEVERITIES[check.severity];
    return {
      key: `check-${checkLayer}-${check.check_code}-${check.object_id}`,
      label,
      rank,
      variant: SEVERITY_VARIANTS[check.severity],
      text: findingText(check.message || check.title, check.object_name),
      where: area ? "Checks" : `${AREA_NAMES[checkLayer]} · Checks`,
      to: { label: "Checks", folder, onOpen: () => onOpen(folder) },
    };
  });
  const findings = (review?.findings ?? [])
    .filter((finding) => !finding.dismissed && (!area || finding.area === area))
    .map((finding) => ({
      ...AI_SEVERITIES[finding.severity],
      key: `ai-${finding.id}`,
      text: findingText(finding.title, finding.table),
      where: <><AiMark /> AI review · {AREA_NAMES[finding.area]}</>,
      to: { label: "AI review", folder: "dw/ai-review", onOpen: () => onOpen("dw/ai-review") },
    }));
  return [...checks, ...findings];
}

export function NeedsAttention({ items, all, pending = false }: {
  items: AttentionItem[];
  all?: SummaryDestination;
  pending?: boolean;
}) {
  const id = useId();
  const limit = 6;
  const sorted = [...items].sort((a, b) => a.rank - b.rank);
  const remaining = sorted.length - limit;
  return (
    <Section id={id} title="Needs attention" action={all && <SummaryLink to={all} />}>
      {sorted.length > 0 ? (
        <ul className="divide-y divide-border rounded-pill border border-border">
          {sorted.slice(0, limit).map((item) => (
            <li key={item.key} className="grid grid-cols-[6rem_minmax(0,1fr)_auto_auto] items-center gap-3 px-4 py-2.5">
              <Badge variant={item.variant} dot className="justify-self-start">{item.label}</Badge>
              <span className="min-w-0 break-words">{item.text}</span>
              <span className="text-right text-xs text-subtle-foreground">{item.where}</span>
              <SummaryLink to={item.to} aria-label={`Open ${item.to.label}`} />
            </li>
          ))}
          {remaining > 0 && <li className="px-4 py-2.5 text-sm text-muted-foreground">+{remaining} more</li>}
        </ul>
      ) : (
        <p className="rounded-pill border border-border px-4 py-2.5 text-sm text-muted-foreground">
          {pending ? "Loading…" : "Nothing needs attention."}
        </p>
      )}
    </Section>
  );
}
