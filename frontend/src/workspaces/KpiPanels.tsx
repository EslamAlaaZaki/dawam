"use client";

import { MoreHorizontal, Plus, X } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { useMemo, useState, type KeyboardEvent, type ReactNode } from "react";

import { ApiError } from "../api/client";
import {
  useCreateKpi,
  useDecideKpi,
  useDecideRuleSuggestion,
  useDeleteKpi,
  useKpiLinks,
  useKpiList,
  useLinkableColumns,
  useUpdateKpi,
  type Kpi,
  type KpiFeasibility,
  type KpiScope,
} from "../api/kpis";
import type { LinkSuggestion } from "../api/kpiAutoLink";
import { useMembers } from "../api/members";
import { useSourceSystems, type SourceSystem } from "../api/systems";
import { allows, type Workspace } from "../api/workspaces";
import { ConfirmDialog } from "../components/entity/ConfirmDialog";
import { EntityFormDialog } from "../components/entity/EntityFormDialog";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "../components/ui/dropdown-menu";
import { Input } from "../components/ui/input";
import {
  Sheet,
  SheetClose,
  SheetContent,
  SheetDescription,
  SheetTitle,
} from "../components/ui/sheet";
import { toast } from "../components/ui/sonner";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "../components/ui/table";
import { Tabs, TabsList, TabsTrigger } from "../components/ui/tabs";
import { cn } from "../lib/utils";
import { Loading } from "../shell/Loading";
import { DocumentedUnder, KpiFields, readKpiFields } from "./KpiForm";
import {
  SystemFilterSelect,
  UnderBadge,
  documentedUnder as documentedUnderOf,
  isRuleSuggestion,
  matchesSystem,
  ruleSuggestionRow,
  type KpiRow,
  type SystemFilter,
} from "./KpiDwParts";
import {
  EditLinks,
  EditLinksButton,
  LinkedColumns,
  LinkStatusBadge,
  LinksRow,
  NO_MODEL_TIP,
} from "./KpiLinksPanel";
import {
  AutoLinkButton,
  AutoLinkKpisButton,
  AutoLinkStatusBar,
  LinkSuggestionsTab,
  SuggestionBlock,
  useAutoLink,
  type AutoLink,
} from "./AutoLink";
import { KpiSuggestJob } from "./KpiSuggestJob";
import { DecidedBy } from "./PiiPanel";
import {
  DetailList,
  EmptyState,
  ErrorText,
  Hint,
  TableCard,
  h3Classes,
  linkButtonClasses,
  monoClasses,
  InfoTip,
  TipItems,
} from "./parts";

const CONFLICT_MESSAGE =
  "Someone else changed this KPI since you opened it. The latest version is loaded: check your edits, then save again.";

// ---------------------------------------------------------------------------------------
// The review: tabs, origin, formula and feasibility badges, and their ⓘ tooltips.

type KpiTab =
  "kpis" | "suggested" | "link-suggestions" | "accepted" | "rejected";

const TABS: readonly { tab: KpiTab; label: string; empty: [string, string] }[] =
  [
    {
      tab: "kpis",
      label: "KPIs",
      empty: ["No KPIs yet", "Add one, or accept a suggestion."],
    },
    {
      tab: "suggested",
      label: "Suggested",
      empty: ["Nothing to review", "New AI suggestions show up here."],
    },
    {
      tab: "link-suggestions",
      label: "Link suggestions",
      empty: [
        "No link suggestions",
        "Start Auto-link KPIs to have the AI suggest links for the KPIs that have none.",
      ],
    },
    {
      tab: "accepted",
      label: "Accepted",
      empty: [
        "No accepted suggestions",
        "Suggestions you accept are listed here.",
      ],
    },
    {
      tab: "rejected",
      label: "Rejected",
      empty: [
        "No rejected suggestions",
        "Rejected and removed suggestions are listed here.",
      ],
    },
  ];

/** Which KPIs a tab holds: the KPIs tab is every live and accepted one. */
function inTab(kpi: Kpi, tab: KpiTab): boolean {
  return tab === "kpis"
    ? kpi.review_state === "live" || kpi.review_state === "accepted"
    : kpi.review_state === tab;
}

type OriginFilter = "all" | "manual" | "ai" | "rule";

const ORIGIN_FILTERS: { origin: OriginFilter; label: string }[] = [
  { origin: "all", label: "All" },
  { origin: "manual", label: "Manual" },
  { origin: "ai", label: "AI" },
  // Rule suggestions come from the DW model, so only the Data Warehouse page has them.
  { origin: "rule", label: "Rule" },
];

const matchesOrigin = (kpi: Kpi, origin: OriginFilter) =>
  origin === "all" ||
  (origin === "manual" ? kpi.origin === "user" : kpi.origin === origin);

const matchesSearch = (kpi: Kpi, query: string) =>
  query === "" ||
  `${kpi.name}\n${kpi.definition}\n${kpi.owner}`
    .toLowerCase()
    .includes(query.toLowerCase());

const DECISION_VERBS = {
  added: "Added by",
  accepted: "Accepted by",
  rejected: "Rejected by",
  removed: "Removed by",
} as const;

const FEASIBILITY: Record<
  KpiFeasibility,
  { label: string; variant: "success" | "warning" | "neutral" }
> = {
  computable: { label: "Computable", variant: "success" },
  needs_mapping: { label: "Needs mapping", variant: "warning" },
  needs_data: { label: "Needs data", variant: "neutral" },
};

function OriginBadge({ origin }: { origin: Kpi["origin"] }) {
  if (origin === "ai") return <Badge variant="accent">AI</Badge>;
  if (origin === "rule") return <Badge variant="info">Rule</Badge>;
  return <Badge>Manual</Badge>;
}

function FormulaBadge({ kpi }: { kpi: Kpi }) {
  if (!kpi.formula_sql) return <Badge>Words only</Badge>;
  return (
    <Badge variant="success">
      SQL · {kpi.link_count} {kpi.link_count === 1 ? "link" : "links"}
    </Badge>
  );
}

function FeasibilityBadge({ feasibility }: { feasibility: KpiFeasibility }) {
  const { label, variant } = FEASIBILITY[feasibility];
  return <Badge variant={variant}>{label}</Badge>;
}

const Dash = () => <span className="text-subtle-foreground">—</span>;

const TIPS = {
  "Documented under": (
    <>
      <p className="m-0">
        <b>Documented under</b>: where the KPI lives.
      </p>
      <TipItems
        items={[
          [
            <Badge key="s">Core Banking</Badge>,
            "A Source System: the KPI uses that system's data only.",
          ],
          [
            <Badge key="d" variant="accent">
              Data Warehouse
            </Badge>,
            "A cross-system KPI, or one from the DW model.",
          ],
        ]}
      />
    </>
  ),
  Origin: (
    <>
      <p className="m-0">
        <b>Origin</b>: where the KPI came from.
      </p>
      <TipItems
        items={[
          [<Badge key="m">Manual</Badge>, "Added by a person."],
          [
            <Badge key="a" variant="accent">
              AI
            </Badge>,
            "Suggested by the AI from the Source Schema, profiles and documents.",
          ],
          [
            <Badge key="r" variant="info">
              Rule
            </Badge>,
            "Generated by DAWAM from the DW model's facts and measures (Data Warehouse page).",
          ],
        ]}
      />
    </>
  ),
  Formula: (
    <>
      <p className="m-0">
        <b>Formula</b>: is the calculation written in SQL yet?
      </p>
      <TipItems
        items={[
          [
            <Badge key="s" variant="success">
              SQL · N links
            </Badge>,
            "Formula SQL is written against the DW Schema and uses N DW columns.",
          ],
          [
            <Badge key="w">Words only</Badge>,
            "Only the formula in words. SQL can be added once the Data Warehouse model exists.",
          ],
        ]}
      />
    </>
  ),
  Links: (
    <>
      <p className="m-0">
        <b>Links</b>: how the KPI is tied to the Data Warehouse model.
      </p>
      <TipItems
        items={[
          [
            <LinkStatusBadge key="s" kpi={{ link_status: "supported" }} />,
            "Linked to at least one measure in Core or Mart.",
          ],
          [
            <LinkStatusBadge
              key="m"
              kpi={{ link_status: "supported", feasibility: "needs_mapping" }}
            />,
            "Linked, but a column it reads isn't mapped yet.",
          ],
          [
            <LinkStatusBadge key="r" kpi={{ link_status: "needs_redesign" }} />,
            "Marked: the data is in a Source System, but Core or Mart needs a redesign to model it.",
          ],
          [
            <LinkStatusBadge key="d" kpi={{ link_status: "not_in_sources" }} />,
            "Marked: no Source System has the data.",
          ],
          [
            <LinkStatusBadge key="n" kpi={{ link_status: "not_linked" }} />,
            "No links to the model yet. Use Edit links in the KPI's panel.",
          ],
          [
            <Badge key="x">—</Badge>,
            "The Data Warehouse has no Core or Mart tables yet.",
          ],
        ]}
      />
    </>
  ),
  Feasibility: (
    <>
      <p className="m-0">
        <b>Feasibility</b>: can this KPI be calculated from the Data Warehouse
        now? DAWAM checks the DW columns it uses.
      </p>
      <TipItems
        items={[
          [
            <FeasibilityBadge key="c" feasibility="computable" />,
            "Every column it needs exists in the DW model and is mapped.",
          ],
          [
            <FeasibilityBadge key="m" feasibility="needs_mapping" />,
            "The columns exist, but some are not mapped from the source yet.",
          ],
          [
            <FeasibilityBadge key="d" feasibility="needs_data" />,
            "A column it needs is not in the DW model.",
          ],
          [
            <Badge key="n">—</Badge>,
            "Not checked yet: the KPI has no DW links (words only).",
          ],
        ]}
      />
    </>
  ),
};

/** A column header, with its ⓘ tooltip when it has one. */
function Head({ children }: { children: string }) {
  const tip = TIPS[children as keyof typeof TIPS];
  return (
    <TableHead>
      {children}
      {tip && <InfoTip label={children}>{tip}</InfoTip>}
    </TableHead>
  );
}

function Decision({
  kpi,
  names,
}: {
  kpi: Kpi;
  names: ReadonlyMap<string, string>;
}) {
  if (!kpi.decision) return <Dash />;
  return (
    <DecidedBy
      verb={DECISION_VERBS[kpi.decision]}
      by={kpi.decided_by}
      at={kpi.decided_at}
      names={names}
    />
  );
}

interface KpiActionHandlers {
  onEdit: (kpi: Kpi) => void;
  onDelete: (kpi: Kpi) => void;
  onDecide: (kpi: KpiRow, action: "accept" | "reject") => void;
  pending: boolean;
  /** Owners and editors: the row's Auto-link button (the KPIs tab only). */
  autoLink?: { auto: AutoLink; onOpenSuggestions: () => void };
}

/** What owners and editors can do to one KPI: Reject / Accept a suggestion, Accept a
 * rejected one after all, else Edit / Delete. `compact` for a table row. */
function KpiActions({
  kpi,
  compact = false,
  handlers,
}: {
  kpi: KpiRow;
  compact?: boolean;
  handlers: KpiActionHandlers;
}) {
  const size = compact ? "sm" : "default";
  if (kpi.review_state === "suggested") {
    return (
      <>
        <Button
          type="button"
          size={size}
          disabled={handlers.pending}
          onClick={() => handlers.onDecide(kpi, "reject")}
        >
          Reject
        </Button>
        <Button
          type="button"
          size={size}
          disabled={handlers.pending}
          onClick={() => handlers.onDecide(kpi, "accept")}
        >
          Accept
        </Button>
      </>
    );
  }
  if (kpi.review_state === "rejected") {
    return (
      <Button
        type="button"
        size={size}
        disabled={handlers.pending}
        onClick={() => handlers.onDecide(kpi, "accept")}
      >
        Accept after all
      </Button>
    );
  }
  if (compact) {
    return (
      <>
        {handlers.autoLink && !isRuleSuggestion(kpi) && (
          <AutoLinkButton
            auto={handlers.autoLink.auto}
            kpiId={kpi.id}
            size="sm"
            onOpenSuggestions={handlers.autoLink.onOpenSuggestions}
          />
        )}
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button
              type="button"
              variant="ghost"
              size="icon"
              aria-label={`Actions for ${kpi.name}`}
            >
              <MoreHorizontal aria-hidden />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem onSelect={() => handlers.onEdit(kpi)}>
              Edit
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              variant="danger"
              onSelect={() => handlers.onDelete(kpi)}
            >
              Delete
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </>
    );
  }
  return (
    <>
      <Button
        type="button"
        size={size}
        variant="secondary"
        onClick={() => handlers.onEdit(kpi)}
      >
        Edit
      </Button>
      <Button
        type="button"
        size={size}
        variant="secondary"
        className="text-danger-strong"
        onClick={() => handlers.onDelete(kpi)}
      >
        Delete
      </Button>
    </>
  );
}

function StatCard({
  label,
  value,
  sub,
}: {
  label: string;
  value: number;
  sub: string;
}) {
  return (
    <div className="rounded-pill border border-border bg-surface-raised px-3.5 py-3">
      <div className="text-xs font-medium text-subtle-foreground">{label}</div>
      <div className="text-2xl font-semibold tabular-nums">{value}</div>
      <div className="text-xs text-muted-foreground">{sub}</div>
    </div>
  );
}

/**
 * The KPIs folder of a Source System (`systemId`) or of the Data Warehouse (`systemId`
 * null), a review like the PII folder: the KPIs tab (added by hand or accepted) for every
 * member, and for owners and editors the Suggested, Accepted and Rejected tabs. Clicking a
 * row opens its details in a side panel. Owners and editors add, edit and delete KPIs and
 * accept or reject the AI's suggestions; deleting an accepted suggestion moves it to Rejected.
 * With `scope.workspaceWide` (the Data Warehouse page) it lists every KPI in the Workspace
 * with a "Documented under" column and filter, and the rule-based suggestions.
 */
export function KpiCatalog({
  workspace,
  scope,
  title,
  hideTitle = false,
  systemName = "Data Warehouse",
}: {
  workspace: Workspace;
  scope: KpiScope;
  title: string;
  /** Keep the title for screen readers only: the breadcrumb already names the page. */
  hideTitle?: boolean;
  /** The Source System the KPIs are documented under; "Data Warehouse" when omitted. */
  systemName?: string;
}) {
  const canEdit = allows(workspace, "kpi.edit");
  // Owners and editors see every tab, archived too; they change KPIs only while active.
  const canSee = allows(workspace, "kpi.view_review");
  const workspaceWide = scope.workspaceWide === true;
  // One request: the KPIs and, on the Data Warehouse page, the rule suggestions.
  const kpis = useKpiList(workspace.id, scope, canSee ? "all" : "catalog");
  const decide = useDecideKpi(workspace.id);
  const decideRule = useDecideRuleSuggestion(workspace.id);
  // Until Core or Mart has a table there is nothing to link to (no list yet: assume there is).
  const linkable = useLinkableColumns(workspace.id, true);
  const noModel = linkable.isSuccess && linkable.data.length === 0;
  const sourceSystems = useSourceSystems(workspace.id);
  const systems = sourceSystems.data ?? [];
  const members = useMembers(workspace.id);
  const names = useMemo(
    () => new Map((members.data ?? []).map((m) => [m.user_id, m.display_name])),
    [members.data],
  );
  // A chat's suggested KPIs link here with `tab=suggested`.
  const searchParams = useSearchParams();
  const linkedTab = searchParams.get("tab");
  const [tab, setTab] = useState<KpiTab>(
    linkedTab === "suggested" || linkedTab === "link-suggestions"
      ? linkedTab
      : "kpis",
  );
  const shownTab: KpiTab = canSee ? tab : "kpis";
  // Auto-link: owners and editors, in an active Workspace.
  const autoLinkOn = canEdit && canSee;
  const auto = useAutoLink(workspace.id, autoLinkOn, noModel);
  // A Source System's page shows only its KPIs' suggestions; the Data Warehouse page all.
  const linkSuggestions = workspaceWide
    ? auto.suggestions
    : auto.suggestions.filter((s) => s.source_system_id === scope.systemId);
  // The KPI whose side panel's Edit links starts from Auto-link's suggestion.
  const [prefillId, setPrefillId] = useState<string | null>(null);
  const [origin, setOrigin] = useState<OriginFilter>("all");
  const [systemFilter, setSystemFilter] = useState<SystemFilter>("all");
  const [query, setQuery] = useState("");
  const [adding, setAdding] = useState(false);
  // A failed KPI check links here with `kpi`: that KPI opens.
  const [openId, setOpenId] = useState<string | null>(searchParams.get("kpi"));
  const [editingId, setEditingId] = useState<string | null>(null);
  // The KPI whose side panel opens straight in Edit links mode (from the Edit KPI form).
  // The KPI Checks page's Edit links opens it that way too (`links=1`).
  const [linksForId, setLinksForId] = useState<string | null>(
    searchParams.get("links") === "1" ? searchParams.get("kpi") : null,
  );
  const [deletingId, setDeletingId] = useState<string | null>(null);

  // A rule suggestion is not a stored KPI: it is a row of Suggested (open) or Rejected.
  const all: KpiRow[] = useMemo(
    () => [
      ...(kpis.data?.kpis ?? []),
      ...(kpis.data?.ruleSuggestions ?? []).map((s) =>
        ruleSuggestionRow(workspace.id, s),
      ),
      ...(kpis.data?.rejectedRuleSuggestions ?? []).map((s) =>
        ruleSuggestionRow(workspace.id, s, s),
      ),
    ],
    [kpis.data, workspace.id],
  );
  // The owners already in use, offered as suggestions in the form.
  const owners = useMemo(
    () => [...new Set(all.map((k) => k.owner.trim()).filter(Boolean))].sort(),
    [all],
  );
  const count = (t: KpiTab) =>
    t === "link-suggestions"
      ? linkSuggestions.length
      : all.filter((k) => inTab(k, t)).length;
  const catalog = all.filter((k) => inTab(k, "kpis"));
  const inShownTab = all.filter((k) => inTab(k, shownTab));
  const searched = inShownTab.filter(
    (k) => matchesSystem(k, systemFilter) && matchesSearch(k, query),
  );
  const rows = searched.filter((k) => matchesOrigin(k, origin));
  // Each origin filter's count: the rows it would show in this tab, system and search.
  const originCount = (o: OriginFilter) =>
    searched.filter((k) => matchesOrigin(k, o)).length;
  const current = TABS.find((t) => t.tab === shownTab)!;
  const opened = all.find((k) => k.id === openId) ?? null;
  // Looked up in the list, so a reload after a version conflict shows the latest version.
  const editing = all.find((k) => k.id === editingId) ?? null;
  const deleting = all.find((k) => k.id === deletingId) ?? null;

  const decided = (kpi: Kpi, action: "accept" | "reject") => {
    setOpenId(null);
    toast.success(
      action === "accept"
        ? `${kpi.name} accepted. It is now in KPIs.`
        : `${kpi.name} rejected.`,
    );
  };

  const openSuggestions = () => {
    setTab("link-suggestions");
    setOpenId(null);
  };
  const editSuggestion = (kpiId: string) => {
    setOpenId(kpiId);
    setLinksForId(kpiId);
    setPrefillId(kpiId);
  };

  const handlers: KpiActionHandlers = {
    pending: decide.isPending || decideRule.isPending,
    autoLink:
      autoLinkOn && shownTab === "kpis"
        ? { auto, onOpenSuggestions: openSuggestions }
        : undefined,
    onEdit: (kpi) => {
      setOpenId(null);
      setEditingId(kpi.id);
    },
    onDelete: (kpi) => {
      setOpenId(null);
      setDeletingId(kpi.id);
    },
    onDecide: (kpi, action) =>
      kpi.ruleKey !== undefined
        ? decideRule.mutate(
            { key: kpi.ruleKey, action },
            { onSuccess: () => decided(kpi, action) },
          )
        : decide.mutate(
            { kpiId: kpi.id, action },
            { onSuccess: () => decided(kpi, action) },
          ),
  };

  const suggestedTab = shownTab === "suggested";
  // The KPIs tab shows how each KPI is linked to the model instead of who decided on it.
  const kpisTab = shownTab === "kpis";
  const heads = [
    "Name",
    ...(workspaceWide ? ["Documented under"] : []),
    "Origin",
    suggestedTab ? "Feasibility" : "Formula",
    "Unit",
    ...(kpisTab ? ["Links"] : []),
    "Owner",
    "Refresh",
    ...(kpisTab ? [] : [suggestedTab ? "Why suggested" : "Decision"]),
  ];

  const openOnEnter = (kpi: KpiRow) => (event: KeyboardEvent) => {
    if (event.key === "Enter" && event.target === event.currentTarget) {
      setOpenId(kpi.id);
    }
  };

  return (
    <section aria-labelledby="folder-title" className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end gap-3">
        <div className="min-w-0 flex-1">
          <h3 id="folder-title" className={hideTitle ? "sr-only" : h3Classes}>
            {title}
          </h3>
        </div>
        {autoLinkOn && (
          // The job reads the whole Workspace: only the Data Warehouse page lists every KPI.
          <AutoLinkKpisButton
            auto={auto}
            kpis={workspaceWide ? catalog : null}
          />
        )}
        {canEdit && canSee && (scope.systemId || workspaceWide) && (
          <KpiSuggestJob
            workspaceId={workspace.id}
            scope={
              scope.systemId
                ? { systemId: scope.systemId }
                : { dataWarehouse: true }
            }
            kpis={kpis.data?.kpis ?? []}
            disabled={workspace.status !== "active"}
            onSuggested={() => {
              setTab("suggested");
              setOrigin("all");
            }}
          />
        )}
        {canEdit && (
          <Button variant="primary" onClick={() => setAdding(true)}>
            <Plus aria-hidden />
            {workspaceWide ? "Add cross-system KPI" : "Add KPI"}
          </Button>
        )}
        {autoLinkOn && (
          <AutoLinkStatusBar
            auto={auto}
            kpis={catalog}
            wholeWorkspace={workspaceWide}
            onOpenSuggestions={openSuggestions}
          />
        )}
      </div>
      {kpis.isSuccess && (
        <div
          className={cn(
            "grid grid-cols-2 gap-3",
            canSee ? "lg:grid-cols-5" : "lg:grid-cols-3",
          )}
        >
          <StatCard
            label="KPIs"
            value={catalog.length}
            sub={`${catalog.filter((k) => k.origin === "user").length} added by hand`}
          />
          <StatCard
            label="Linked"
            value={catalog.filter((k) => k.link_count > 0).length}
            sub={`of ${catalog.length} KPIs`}
          />
          <StatCard
            label="With formula SQL"
            value={catalog.filter((k) => k.formula_sql).length}
            sub={`of ${catalog.length} KPIs`}
          />
          {canSee && (
            <StatCard
              label="To review"
              value={count("suggested")}
              sub={workspaceWide ? "AI and rule suggestions" : "AI suggestions"}
            />
          )}
          {canSee && (
            <StatCard
              label="Rejected"
              value={count("rejected")}
              sub="incl. removed suggestions"
            />
          )}
        </div>
      )}
      <div className="flex flex-wrap items-center gap-3 border-b border-border">
        <Tabs
          value={shownTab}
          onValueChange={(value) => setTab(value as KpiTab)}
        >
          <TabsList className="border-b-0 px-0">
            {TABS.filter(
              (t) =>
                (canSee || t.tab === "kpis") &&
                (autoLinkOn || t.tab !== "link-suggestions"),
            ).map((t) => (
              <TabsTrigger
                key={t.tab}
                value={t.tab}
                className="flex items-center gap-1.5 text-sm"
              >
                {t.label}
                {(t.tab === "suggested"
                  ? count("suggested")
                  : t.tab === "link-suggestions"
                    ? count(t.tab)
                    : 0) > 0 && (
                  <span
                    aria-hidden
                    className="size-1.5 rounded-full bg-warning"
                  />
                )}
                {(kpis.isSuccess || t.tab === "link-suggestions") && (
                  <span className="rounded-md bg-muted px-1.5 text-xs font-normal text-subtle-foreground tabular-nums">
                    {count(t.tab)}
                  </span>
                )}
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
        <div className="ms-auto flex flex-wrap items-center gap-1 pb-1.5">
          {workspaceWide && (
            <SystemFilterSelect
              value={systemFilter}
              systems={systems}
              onChange={setSystemFilter}
            />
          )}
          <Input
            type="search"
            aria-label="Search KPIs"
            placeholder="Search KPIs"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            className="h-7 w-52 max-w-full text-sm"
          />
          <div
            role="group"
            aria-label="Filter by origin"
            className="flex gap-1"
          >
            {ORIGIN_FILTERS.filter(
              (f) => workspaceWide || f.origin !== "rule",
            ).map((f) => (
              <Button
                key={f.origin}
                type="button"
                size="sm"
                variant="secondary"
                className={
                  origin === f.origin
                    ? "border-transparent bg-primary-subtle text-primary"
                    : "border-border text-muted-foreground"
                }
                aria-pressed={origin === f.origin}
                onClick={() => setOrigin(f.origin)}
              >
                {f.label}
                {kpis.isSuccess && (
                  <span
                    aria-hidden
                    className="rounded-md bg-muted px-1.5 text-xs font-normal text-subtle-foreground tabular-nums"
                  >
                    {originCount(f.origin)}
                  </span>
                )}
              </Button>
            ))}
          </div>
        </div>
      </div>
      {!canEdit && (
        <Hint>
          {canSee
            ? "Read only. This Workspace is archived."
            : "Only owners and editors can document KPIs."}
        </Hint>
      )}
      {decide.isError && <ErrorText>{decide.error.message}</ErrorText>}
      {decideRule.isError && <ErrorText>{decideRule.error.message}</ErrorText>}
      {kpis.isPending && <Loading label="Loading KPIs…" className="p-0" />}
      {kpis.isError && (
        <ErrorText>Could not load the KPIs: {kpis.error.message}</ErrorText>
      )}
      {autoLinkOn && shownTab === "link-suggestions" && (
        <LinkSuggestionsTab
          workspaceId={workspace.id}
          systemId={workspaceWide ? null : (scope.systemId ?? null)}
          canEdit={canEdit}
          suggestions={linkSuggestions}
          onDelete={setDeletingId}
          systems={systems}
          onEdit={editSuggestion}
        />
      )}
      {kpis.isSuccess &&
        shownTab !== "link-suggestions" &&
        rows.length === 0 && (
          <EmptyState
            title={inShownTab.length ? "No matches" : current.empty[0]}
          >
            {inShownTab.length
              ? "No KPI here matches the search or filter."
              : workspaceWide && shownTab === "suggested"
                ? "New AI and rule suggestions show up here."
                : current.empty[1]}
          </EmptyState>
        )}
      {kpis.isSuccess && shownTab !== "link-suggestions" && rows.length > 0 && (
        <TableCard>
          <Table aria-label={`${current.label} list`}>
            <TableHeader>
              <TableRow>
                {heads.map((h) => (
                  <Head key={h}>{h}</Head>
                ))}
                {canEdit && (
                  <TableHead>
                    <span className="sr-only">Actions</span>
                  </TableHead>
                )}
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((kpi) => (
                <TableRow
                  key={kpi.id}
                  tabIndex={0}
                  className={cn(
                    "cursor-pointer",
                    openId === kpi.id && "[&>td]:bg-primary-subtle",
                    shownTab === "rejected" && "text-muted-foreground",
                  )}
                  onClick={() => setOpenId(kpi.id)}
                  onKeyDown={openOnEnter(kpi)}
                >
                  <TableCell className="align-top whitespace-normal">
                    <button
                      type="button"
                      className={cn(linkButtonClasses, "font-medium")}
                      onClick={(event) => {
                        event.stopPropagation();
                        setOpenId(kpi.id);
                      }}
                    >
                      {kpi.name}
                    </button>
                    {kpi.definition && (
                      <p className="m-0 mt-0.5 line-clamp-2 max-w-80 text-xs text-muted-foreground">
                        {kpi.definition}
                      </p>
                    )}
                  </TableCell>
                  {workspaceWide && (
                    <TableCell className="align-top">
                      <UnderBadge kpi={kpi} systems={systems} />
                    </TableCell>
                  )}
                  <TableCell className="align-top">
                    <OriginBadge origin={kpi.origin} />
                  </TableCell>
                  <TableCell className="align-top">
                    {suggestedTab ? (
                      kpi.feasibility ? (
                        <FeasibilityBadge feasibility={kpi.feasibility} />
                      ) : (
                        <Dash />
                      )
                    ) : (
                      <FormulaBadge kpi={kpi} />
                    )}
                  </TableCell>
                  <TableCell className="align-top">
                    {kpi.unit || <Dash />}
                  </TableCell>
                  {kpisTab && (
                    <TableCell className="align-top">
                      <LinkStatusBadge kpi={kpi} noModel={noModel} />
                    </TableCell>
                  )}
                  <TableCell className="align-top">
                    {kpi.owner || <Dash />}
                  </TableCell>
                  <TableCell className="align-top">
                    {kpi.refresh_frequency || <Dash />}
                  </TableCell>
                  {!kpisTab && (
                    <TableCell className="align-top whitespace-normal">
                      {suggestedTab ? (
                        <p className="m-0 max-w-64 text-xs text-muted-foreground">
                          {kpi.rationale ?? "—"}
                        </p>
                      ) : (
                        <Decision kpi={kpi} names={names} />
                      )}
                    </TableCell>
                  )}
                  {canEdit && (
                    <TableCell
                      className="align-top"
                      onClick={(event) => event.stopPropagation()}
                    >
                      <div className="flex justify-end gap-1.5">
                        <KpiActions kpi={kpi} compact handlers={handlers} />
                      </div>
                    </TableCell>
                  )}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableCard>
      )}
      <KpiDetails
        workspaceId={workspace.id}
        kpi={opened}
        names={names}
        systems={systems}
        actions={
          opened && canEdit ? (
            <KpiActions kpi={opened} handlers={handlers} />
          ) : null
        }
        noModel={noModel}
        canEditLinks={
          canEdit &&
          opened != null &&
          inTab(opened, "kpis") &&
          !isRuleSuggestion(opened)
        }
        editingLinks={opened != null && opened.id === linksForId}
        onEditingLinks={(on) => {
          setLinksForId(on && opened ? opened.id : null);
          setPrefillId(null);
        }}
        autoLink={
          autoLinkOn ? { auto, onOpenSuggestions: openSuggestions } : undefined
        }
        suggestion={opened ? auto.waiting.get(opened.id) : undefined}
        prefill={opened != null && opened.id === prefillId}
        onEditSuggestion={() => opened && editSuggestion(opened.id)}
        onClose={() => {
          setOpenId(null);
          setLinksForId(null);
          setPrefillId(null);
        }}
      />
      {canEdit && (
        <AddKpiDialog
          workspaceId={workspace.id}
          scope={scope}
          documentedUnder={workspaceWide ? "Data Warehouse" : systemName}
          owners={owners}
          crossSystem={workspaceWide}
          open={adding}
          onOpenChange={setAdding}
        />
      )}
      {canEdit && editing && (
        <EditKpiDialog
          workspaceId={workspace.id}
          kpi={editing}
          documentedUnder={documentedUnderOf(editing, systems)}
          owners={owners}
          reload={() => void kpis.refetch()}
          canEditLinks={inTab(editing, "kpis")}
          noModel={noModel}
          onEditLinks={() => {
            setEditingId(null);
            setOpenId(editing.id);
            setLinksForId(editing.id);
          }}
          open
          onOpenChange={(open) => !open && setEditingId(null)}
        />
      )}
      {canEdit && deleting && (
        <DeleteKpiDialog
          workspaceId={workspace.id}
          kpi={deleting}
          onClose={() => setDeletingId(null)}
        />
      )}
    </section>
  );
}

/** A section of the details panel: a small label over its content. */
function DetailSection({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  return (
    <div className="flex flex-col gap-1.5">
      <p className="m-0 text-xs font-medium text-subtle-foreground">{label}</p>
      <div className="text-sm">{children}</div>
    </div>
  );
}

/** One KPI's details in a side panel (any member), with the row's actions in its footer. */
function KpiDetails({
  workspaceId,
  kpi,
  names,
  systems,
  actions,
  canEditLinks,
  noModel,
  editingLinks,
  onEditingLinks,
  autoLink,
  suggestion,
  prefill,
  onEditSuggestion,
  onClose,
}: {
  workspaceId: string;
  kpi: KpiRow | null;
  names: ReadonlyMap<string, string>;
  systems: readonly SourceSystem[];
  actions: ReactNode;
  /** Owners and editors, on a KPI of the KPIs tab (live or accepted), in an active Workspace. */
  canEditLinks: boolean;
  /** Core and Mart have no tables yet: links cannot be edited. */
  noModel: boolean;
  /** The panel is in Edit links mode (it can start there, from the Edit KPI form). */
  editingLinks: boolean;
  onEditingLinks: (editing: boolean) => void;
  /** Owners and editors: Auto-link, and the suggestion waiting for this KPI. */
  autoLink?: { auto: AutoLink; onOpenSuggestions: () => void };
  suggestion?: LinkSuggestion;
  /** Edit links starts from the suggestion. */
  prefill: boolean;
  onEditSuggestion: () => void;
  onClose: () => void;
}) {
  // A KPI of the KPIs tab shows the "Linked columns" section; others keep their plain list.
  const inCatalog = kpi != null && inTab(kpi, "kpis") && !isRuleSuggestion(kpi);
  // A rule suggestion is not stored yet: it brings its columns with it.
  const links = useKpiLinks(
    workspaceId,
    kpi?.id ?? "",
    kpi != null && kpi.link_count > 0 && !isRuleSuggestion(kpi),
  );
  // A KPI without links shows none, whatever an earlier read left in the cache.
  const linked = kpi != null && kpi.link_count > 0 ? (links.data ?? []) : [];

  return (
    <Sheet
      open={kpi != null}
      onOpenChange={(open) => {
        if (!open) {
          onEditingLinks(false);
          onClose();
        }
      }}
    >
      {kpi && (
        <SheetContent side="right" className="bg-surface-raised">
          <header className="flex items-start gap-3 border-b border-border px-5 py-4">
            <div className="min-w-0 flex-1">
              <SheetTitle className="text-lg font-semibold">
                {kpi.name}
              </SheetTitle>
              <SheetDescription
                className={
                  editingLinks
                    ? "m-0 text-xs text-subtle-foreground"
                    : "sr-only"
                }
              >
                {editingLinks
                  ? `${documentedUnderOf(kpi, systems)} · Edit links`
                  : "KPI details"}
              </SheetDescription>
              <div className="mt-1 flex flex-wrap gap-1.5">
                <OriginBadge origin={kpi.origin} />
                {kpi.review_state === "suggested" && (
                  <Badge variant="warning">Suggested</Badge>
                )}
                {kpi.review_state === "rejected" && <Badge>Rejected</Badge>}
                {kpi.feasibility && (
                  <FeasibilityBadge feasibility={kpi.feasibility} />
                )}
              </div>
            </div>
            <SheetClose asChild>
              <Button
                type="button"
                variant="ghost"
                size="icon"
                aria-label="Close"
              >
                <X aria-hidden />
              </Button>
            </SheetClose>
          </header>
          {editingLinks && kpi.link_count > 0 && links.isLoading ? (
            <p className="m-0 px-5 py-4 text-sm text-muted-foreground">
              Loading…
            </p>
          ) : editingLinks ? (
            <EditLinks
              workspaceId={workspaceId}
              kpi={kpi}
              links={linked}
              suggestion={prefill ? suggestion : undefined}
              onDone={() => onEditingLinks(false)}
            />
          ) : (
            <>
              <div className="flex flex-1 flex-col gap-4 overflow-y-auto px-5 py-4">
                {suggestion && inCatalog && (
                  <SuggestionBlock
                    workspaceId={workspaceId}
                    suggestion={suggestion}
                    onEdit={onEditSuggestion}
                  />
                )}
                {kpi.origin === "ai" && kpi.rationale && (
                  <div
                    aria-label="AI rationale"
                    className="rounded-lg bg-ai-subtle px-3 py-2.5 text-sm"
                  >
                    <span className="mb-0.5 block text-xs font-medium text-primary">
                      Why the AI suggested it
                    </span>
                    {kpi.rationale}
                  </div>
                )}
                {inCatalog && (
                  <LinkedColumns
                    kpi={kpi}
                    links={linked}
                    loading={kpi.link_count > 0 && links.isLoading}
                    error={links.isError ? links.error : null}
                    noModel={noModel}
                  />
                )}
                {kpi.based_on.length > 0 && (
                  <DetailSection label="Based on">
                    <ul className="m-0 flex list-none flex-col gap-1 p-0">
                      {kpi.based_on.map((name) => (
                        <li key={name} className={cn(monoClasses, "text-xs")}>
                          {name}
                        </li>
                      ))}
                    </ul>
                  </DetailSection>
                )}
                <DetailSection label="Definition">
                  {kpi.definition || <Dash />}
                </DetailSection>
                <DetailSection label="Formula in words">
                  {kpi.formula_text || <Dash />}
                </DetailSection>
                <DetailSection label="Formula SQL">
                  {kpi.formula_sql ? (
                    <code
                      className={cn(
                        monoClasses,
                        "block rounded-md border border-border bg-surface p-2 text-xs break-words whitespace-pre-wrap",
                      )}
                    >
                      {kpi.formula_sql}
                    </code>
                  ) : (
                    <span className="text-muted-foreground">
                      Not set. Owners and editors can add it in Edit KPI.
                    </span>
                  )}
                </DetailSection>
                {!inCatalog && kpi.link_count > 0 && (
                  <DetailSection label="Linked DW columns">
                    {kpi.ruleLinks ? (
                      <ul className="m-0 flex list-none flex-col gap-1 p-0">
                        {kpi.ruleLinks.map((label) => (
                          <li
                            key={label}
                            className={cn(monoClasses, "text-xs")}
                          >
                            {label}
                          </li>
                        ))}
                      </ul>
                    ) : links.isSuccess ? (
                      <ul className="m-0 flex list-none flex-col gap-1 p-0">
                        {links.data.map((link) => (
                          <li
                            key={link.dw_column_id}
                            className={cn(monoClasses, "text-xs")}
                          >
                            {link.layer}.{link.table_name}.{link.column_name}
                          </li>
                        ))}
                      </ul>
                    ) : links.isError ? (
                      <ErrorText>
                        Could not load the links: {links.error.message}
                      </ErrorText>
                    ) : (
                      <span className="text-muted-foreground">Loading…</span>
                    )}
                  </DetailSection>
                )}
                <DetailList className="m-0 gap-y-2.5 text-sm [&_dd]:m-0 [&_dt]:font-normal [&_dt]:text-subtle-foreground">
                  <dt>Documented under</dt>
                  <dd>
                    <UnderBadge kpi={kpi} systems={systems} />
                  </dd>
                  <dt>Unit</dt>
                  <dd>{kpi.unit || <Dash />}</dd>
                  <dt>Aggregation</dt>
                  <dd>{kpi.aggregation || <Dash />}</dd>
                  <dt>Owner</dt>
                  <dd>{kpi.owner || <Dash />}</dd>
                  <dt>Refresh</dt>
                  <dd>{kpi.refresh_frequency || <Dash />}</dd>
                  <dt>Targets</dt>
                  <dd>
                    {kpi.targets.length ? (
                      kpi.targets.map((t, i) => (
                        <div key={i} className="tabular-nums">
                          {`${t.label}: ${t.value}`}
                        </div>
                      ))
                    ) : (
                      <Dash />
                    )}
                  </dd>
                  {kpi.feasibility && (
                    <>
                      <dt>
                        Feasibility
                        <InfoTip label="Feasibility">
                          {TIPS.Feasibility}
                        </InfoTip>
                      </dt>
                      <dd>
                        <FeasibilityBadge feasibility={kpi.feasibility} />
                      </dd>
                    </>
                  )}
                  <dt>Decision</dt>
                  <dd>
                    <Decision kpi={kpi} names={names} />
                  </dd>
                </DetailList>
              </div>
              {(actions || canEditLinks) && (
                <footer className="flex flex-wrap justify-end gap-2 border-t border-border px-5 py-3">
                  {canEditLinks && autoLink && !suggestion && (
                    <AutoLinkButton
                      auto={autoLink.auto}
                      kpiId={kpi.id}
                      onOpenSuggestions={autoLink.onOpenSuggestions}
                    />
                  )}
                  {canEditLinks && (
                    <EditLinksButton
                      disabled={links.isLoading || links.isError}
                      tip={noModel ? NO_MODEL_TIP : undefined}
                      onClick={() => onEditingLinks(true)}
                    />
                  )}
                  {actions}
                </footer>
              )}
            </>
          )}
        </SheetContent>
      )}
    </Sheet>
  );
}

function AddKpiDialog({
  workspaceId,
  scope,
  documentedUnder,
  owners,
  crossSystem,
  open,
  onOpenChange,
}: {
  workspaceId: string;
  scope: KpiScope;
  documentedUnder: string;
  owners: readonly string[];
  /** The Data Warehouse page adds cross-system KPIs, documented under the Data Warehouse. */
  crossSystem: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const create = useCreateKpi(workspaceId);
  const [problem, setProblem] = useState<string | null>(null);

  function onSubmit(form: FormData) {
    const fields = readKpiFields(form);
    if (typeof fields === "string") {
      setProblem(fields);
      return;
    }
    setProblem(null);
    create.mutate(
      { ...fields, source_system_id: crossSystem ? null : scope.systemId },
      {
        onSuccess: (kpi) => {
          toast.success(`${kpi.name} added.`);
          onOpenChange(false);
        },
      },
    );
  }

  return (
    <EntityFormDialog
      open={open}
      onOpenChange={(next) => {
        if (!next) {
          create.reset();
          setProblem(null);
        }
        onOpenChange(next);
      }}
      sectioned
      meta={<DocumentedUnder name={documentedUnder} />}
      title={crossSystem ? "Add cross-system KPI" : "Add KPI"}
      description={
        crossSystem
          ? "Document a KPI that needs more than one Source System: what it means and how it is calculated."
          : "Document a KPI: what it means and how it is calculated."
      }
      submitLabel={crossSystem ? "Add cross-system KPI" : "Add KPI"}
      onSubmit={onSubmit}
      pending={create.isPending}
      error={problem ? new Error(problem) : create.error}
    >
      <KpiFields owners={owners} />
    </EntityFormDialog>
  );
}

/** Asks before deleting, saying what happens: a KPI that came from a suggestion moves to
 * Rejected ("Removed by"), one added by hand is removed for good. */
function DeleteKpiDialog({
  workspaceId,
  kpi,
  onClose,
}: {
  workspaceId: string;
  kpi: Kpi;
  onClose: () => void;
}) {
  const remove = useDeleteKpi(workspaceId, kpi.id);
  const fromSuggestion = kpi.review_state !== "live";

  return (
    <ConfirmDialog
      open
      onOpenChange={(next) => !next && onClose()}
      title={`Delete ${kpi.name}?`}
      description={
        fromSuggestion
          ? "This KPI came from a suggestion. It moves to Rejected as “Removed by you”, and the same suggestion won't come back. You can accept it again from there."
          : kpi.origin === "user"
            ? "This KPI was added by hand. It is removed for good."
            : "This KPI is removed for good."
      }
      confirmLabel="Delete KPI"
      pending={remove.isPending}
      error={remove.error}
      onConfirm={() =>
        remove.mutate(undefined, {
          onSuccess: () => {
            toast.success(
              fromSuggestion
                ? `${kpi.name} moved to Rejected.`
                : `${kpi.name} deleted.`,
            );
            onClose();
          },
        })
      }
    />
  );
}

/** One KPI's fields, saved against the version that was opened. */
function EditKpiDialog({
  workspaceId,
  kpi,
  documentedUnder,
  owners,
  reload,
  canEditLinks,
  noModel,
  onEditLinks,
  open,
  onOpenChange,
}: {
  workspaceId: string;
  kpi: Kpi;
  documentedUnder: string;
  owners: readonly string[];
  reload: () => void;
  /** The KPI is in the KPIs tab (live or accepted): its links can be edited. */
  canEditLinks: boolean;
  noModel: boolean;
  /** Closes this form and opens the KPI's side panel in Edit links mode. */
  onEditLinks: () => void;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const update = useUpdateKpi(workspaceId, kpi.id);
  const [problem, setProblem] = useState<string | null>(null);
  const [changed, setChanged] = useState(false);
  const conflict =
    update.error instanceof ApiError &&
    update.error.code === "version_conflict";

  function onSubmit(form: FormData) {
    const fields = readKpiFields(form);
    if (typeof fields === "string") {
      setProblem(fields);
      return;
    }
    setProblem(null);
    update.mutate(
      { version: kpi.version, ...fields },
      {
        onSuccess: () => {
          toast.success("Saved.");
          onOpenChange(false);
        },
        // The newer version loads, so saving again works.
        onError: (error) => {
          if (error instanceof ApiError && error.code === "version_conflict") {
            reload();
          }
        },
      },
    );
  }

  return (
    <EntityFormDialog
      open={open}
      onOpenChange={(next) => {
        if (!next) {
          update.reset();
          setProblem(null);
        }
        onOpenChange(next);
      }}
      sectioned
      meta={<DocumentedUnder name={documentedUnder} />}
      title="Edit KPI"
      description={kpi.name}
      submitLabel="Save"
      onSubmit={onSubmit}
      pending={update.isPending}
      error={
        problem
          ? new Error(problem)
          : conflict
            ? new Error(CONFLICT_MESSAGE)
            : update.error
      }
    >
      {/* Any edit bubbles up here, so the Edit links button knows there is something to lose. */}
      <div
        className="contents"
        onInput={() => setChanged(true)}
        onChange={() => setChanged(true)}
      >
        <KpiFields
          initial={kpi}
          owners={owners}
          afterFormulaSql={
            canEditLinks && (
              <LinksRow
                kpi={kpi}
                changed={changed}
                noModel={noModel}
                onEdit={onEditLinks}
              />
            )
          }
        />
      </div>
    </EntityFormDialog>
  );
}
