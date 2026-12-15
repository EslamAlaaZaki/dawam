import { Pencil, Plus, Trash2 } from "lucide-react";
import { useState, type FormEvent, type ReactNode } from "react";

import { useAdminWorkspaces } from "../api/adminWorkspaces";
import {
  useClearWorkspaceBudget,
  useClearWorkspaceCostBudget,
  useLlmBudgets,
  useLlmUsage,
  useSetInstallationBudget,
  useSetInstallationCostBudget,
  useSetWorkspaceBudget,
  useSetWorkspaceCostBudget,
  type CostBudgetInput,
  type LlmBudgets,
  type LlmUsage,
} from "../api/llmSettings";
import { ConfirmDialog } from "../components/entity/ConfirmDialog";
import { EntityRowMenu } from "../components/entity/EntityTable";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { cn } from "../lib/utils";
import { Loading } from "../shell/Loading";
import { FieldSelect } from "../components/ui/field-select";
import { AdminFormDialog, ErrorText, h3Classes, labelClasses, TableCard } from "./parts";

type Limits = { tokens: number | null; cost: CostBudgetInput | null };
type WorkspaceLimits = Limits & { id: string; name: string };
type UsageTotals = LlmUsage["totals"];
type Editor =
  | { kind: "installation"; limits: Limits }
  | { kind: "add" }
  | { kind: "workspace"; limits: WorkspaceLimits };

const noLimits: Limits = { tokens: null, cost: null };
const tokenFormat = new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 });
const monthFormat = new Intl.DateTimeFormat("en", { month: "long", year: "numeric", timeZone: "UTC" });

function workspaceLimits(data: LlmBudgets) {
  const rows = new Map<string, WorkspaceLimits>();
  for (const row of data.workspaces) {
    rows.set(row.workspace_id, {
      id: row.workspace_id,
      name: row.workspace_name ?? row.workspace_id,
      tokens: row.monthly_token_budget,
      cost: null,
    });
  }
  for (const row of data.workspace_cost_budgets) {
    const existing = rows.get(row.workspace_id);
    rows.set(row.workspace_id, {
      id: row.workspace_id,
      name: row.workspace_name ?? existing?.name ?? row.workspace_id,
      tokens: existing?.tokens ?? null,
      cost: row.budget,
    });
  }
  return rows;
}

function costUsed(totals: UsageTotals, currency: string) {
  return totals.cost.amounts.find((amount) => amount.currency === currency)?.amount ?? "0";
}

function tokenPercent(used: number, limit: number) {
  return limit === 0 ? 100 : Math.floor((used / limit) * 100);
}

/** Represent a plain or scientific decimal as units × 10 to the negative scale. */
function costDecimal(amount: string) {
  const [coefficient = "", exponent = "0"] = amount.toLowerCase().split("e");
  const [whole = "", fraction = ""] = coefficient.split(".");
  const digits = (whole + fraction).replace(/^[+-]?0*/, "");
  if (!digits) return { units: 0n, scale: 0 };

  const significant = digits.replace(/0+$/, "");
  const sign = coefficient.startsWith("-") ? -1n : 1n;
  return {
    units: sign * BigInt(significant),
    scale: fraction.length - Number(exponent) - (digits.length - significant.length),
  };
}

function costPercent(used: string, limit: string) {
  const budget = costDecimal(limit);
  if (budget.units === 0n) return 100;
  const spend = costDecimal(used);
  const scale = Math.max(budget.scale, spend.scale);
  const usedUnits = spend.units * 10n ** BigInt(scale - spend.scale);
  const limitUnits = budget.units * 10n ** BigInt(scale - budget.scale);
  return Number((usedUnits * 100n) / limitUnits);
}

function tokensLimit(limit: number | null) {
  return limit === null ? null : limit.toLocaleString("en");
}

function formatCostDecimal(amount: string, minimumFractionDigits = 0) {
  const { units, scale } = costDecimal(amount);
  const sign = units < 0n ? "-" : "";
  const digits = (units < 0n ? -units : units).toString();
  const whole = scale > 0 ? digits.slice(0, -scale) || "0" : digits + "0".repeat(-scale);
  const fraction = (scale > 0 ? digits.slice(-scale).padStart(scale, "0") : "")
    .padEnd(minimumFractionDigits, "0");
  return sign + BigInt(whole).toLocaleString("en") + (fraction ? "." + fraction : "");
}

function costLimit(limit: CostBudgetInput | null) {
  return limit && (limit.currency + " " + formatCostDecimal(limit.amount));
}

function normalizedAmount(amount: string | undefined) {
  if (amount === undefined) return undefined;
  const { units, scale } = costDecimal(amount);
  return units.toString() + ":" + scale;
}

function LimitMeter({
  percent,
  caption,
  workspace = false,
}: {
  percent: number | null;
  caption: string;
  workspace?: boolean;
}) {
  const stopped = percent !== null && percent >= 100;
  const warning = percent !== null && percent >= 80;

  return (
    <div className="flex items-center gap-2.5">
      <div aria-hidden className="h-1 min-w-12 flex-1 overflow-hidden rounded-full bg-muted">
        {percent !== null && (
          <div
            className={cn("h-full", stopped ? "bg-danger" : warning ? "bg-warning" : "bg-primary")}
            style={{ width: Math.min(percent, 100) + "%" }}
          />
        )}
      </div>
      <span className={cn(
        "whitespace-nowrap text-xs tabular-nums",
        workspace && "min-w-36",
        stopped ? "text-danger-strong" : warning ? "text-warning-strong" : "text-subtle-foreground",
      )}>
        {caption}
        {percent !== null && (" · " + percent.toLocaleString("en") + "%")}
        {stopped && ", stopped"}
      </span>
    </div>
  );
}

function InstallationLimit({
  label,
  value,
  children,
}: {
  label: string;
  value: string | null;
  children?: ReactNode;
}) {
  return (
    <div className="min-w-0 px-5 py-4">
      <p className="text-xs text-muted-foreground">{label}</p>
      <p className={cn("mt-0.5 text-2xl font-semibold tabular-nums", value === null && "text-subtle-foreground")}>
        {value ?? "No limit"}
      </p>
      <div className="mt-2.5 space-y-1.5">{children}</div>
    </div>
  );
}

type SaveLimits = (
  workspaceId: string | null,
  previous: Limits,
  next: Limits,
  onProgress: (saved: Limits) => void,
) => Promise<void>;

export function BudgetsSection() {
  const budgets = useLlmBudgets();
  const workspaces = useAdminWorkspaces();
  const usage = useLlmUsage(undefined);
  const setInstallation = useSetInstallationBudget();
  const setInstallationCost = useSetInstallationCostBudget();
  const setWorkspace = useSetWorkspaceBudget();
  const setWorkspaceCost = useSetWorkspaceCostBudget();
  const clearWorkspace = useClearWorkspaceBudget();
  const clearWorkspaceCost = useClearWorkspaceCostBudget();
  const [editor, setEditor] = useState<Editor | null>(null);
  const [removing, setRemoving] = useState<WorkspaceLimits | null>(null);
  const [removePending, setRemovePending] = useState(false);
  const [removeError, setRemoveError] = useState<Error | null>(null);
  if (budgets.isPending) return <Loading />;
  if (budgets.isError) return <ErrorText>Could not load the budgets.</ErrorText>;

  const rows = workspaceLimits(budgets.data);
  const installation = {
    tokens: budgets.data.installation_monthly_token_budget,
    cost: budgets.data.installation_monthly_cost_budget,
  };
  const choices = workspaces.data?.pages.flatMap((page) => page.items) ?? [];
  const totals = usage.data?.totals;
  const usageByWorkspace = new Map(usage.data?.workspaces.map((row) => [row.workspace_id, row.totals]));
  const month = monthFormat.format(usage.data ? new Date(usage.data.month + "-01T00:00:00Z") : new Date());

  const saveLimits: SaveLimits = async (workspaceId, previous, next, onProgress) => {
    // Record each success so retries only send changes that still need saving.
    if (next.tokens !== previous.tokens) {
      if (workspaceId === null) await setInstallation.mutateAsync(next.tokens);
      else if (next.tokens === null) await clearWorkspace.mutateAsync(workspaceId);
      else await setWorkspace.mutateAsync({ workspaceId, tokens: next.tokens });
      onProgress({ tokens: next.tokens, cost: previous.cost });
    }
    if (
      next.cost?.currency !== previous.cost?.currency ||
      normalizedAmount(next.cost?.amount) !== normalizedAmount(previous.cost?.amount)
    ) {
      if (workspaceId === null) await setInstallationCost.mutateAsync(next.cost);
      else if (next.cost === null) await clearWorkspaceCost.mutateAsync(workspaceId);
      else await setWorkspaceCost.mutateAsync({ workspaceId, budget: next.cost });
      onProgress(next);
    }
  };

  async function removeLimits(row: WorkspaceLimits) {
    setRemovePending(true);
    setRemoveError(null);
    try {
      await saveLimits(row.id, row, noLimits, (saved) => setRemoving({ ...row, ...saved }));
      setRemoving(null);
    } catch (error) {
      setRemoveError(error as Error);
    } finally {
      setRemovePending(false);
    }
  }

  const costUsedThisMonth = installation.cost && totals ? costUsed(totals, installation.cost.currency) : null;

  return (
    <div className="flex flex-col gap-4">
      <p className="text-muted-foreground">
        Monthly limits. Whichever limit is reached first stops AI use until the month ends. No limit set: no cap.
      </p>
      <section aria-labelledby="installation-limits" className="overflow-hidden rounded-pill border border-border bg-surface-raised">
        <div className="flex items-center gap-3 border-b border-border bg-surface px-5 py-3.5">
          <div className="flex-1">
            <h2 id="installation-limits" className={h3Classes}>Installation</h2>
            <p className="text-sm text-muted-foreground">All Workspaces together, {month}.</p>
          </div>
          <Button type="button" onClick={() => setEditor({ kind: "installation", limits: installation })}>Edit limits</Button>
        </div>
        <div className="grid grid-cols-2 divide-x divide-border">
          <InstallationLimit label="Tokens per month" value={tokensLimit(installation.tokens)}>
            {totals && (
              <LimitMeter
                percent={installation.tokens === null ? null : tokenPercent(totals.total_tokens, installation.tokens)}
                caption={tokenFormat.format(totals.total_tokens) + " used"}
              />
            )}
          </InstallationLimit>
          <InstallationLimit label="Cost per month" value={costLimit(installation.cost)}>
            {installation.cost && (
              <>
                {costUsedThisMonth !== null && (
                  <LimitMeter
                    percent={costPercent(costUsedThisMonth, installation.cost.amount)}
                    caption={installation.cost.currency + " " + formatCostDecimal(costUsedThisMonth, 2) + " used"}
                  />
                )}
                <p className="text-xs text-subtle-foreground">Only models priced in {installation.cost.currency} count.</p>
              </>
            )}
          </InstallationLimit>
        </div>
      </section>
      {usage.isError && <ErrorText>Could not load the usage.</ErrorText>}
      <div className="mt-2 flex items-end gap-3">
        <div className="flex-1">
          <h2 className={h3Classes}>Workspace limits</h2>
          <p className="text-sm text-muted-foreground">A Workspace without its own limit shares the installation limit.</p>
        </div>
        <Button type="button" onClick={() => setEditor({ kind: "add" })}>
          <Plus aria-hidden /> Add Workspace limit
        </Button>
      </div>
      <TableCard>
        <Table aria-label="Workspace limits" className="[&_thead_th]:h-9 [&_tbody_td]:h-14">
          <TableHeader>
            <TableRow>
              <TableHead className="w-1/4">Workspace</TableHead>
              <TableHead className="text-right">Tokens per month</TableHead>
              <TableHead className="text-right">Cost per month</TableHead>
              <TableHead className="w-2/5">Used this month</TableHead>
              <TableHead className="w-12"><span className="sr-only">Actions</span></TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {[...rows.values()].map((row) => {
              const workspaceTotals = usageByWorkspace.get(row.id);
              const usedTokens = workspaceTotals?.total_tokens ?? 0;
              const usedCost = workspaceTotals && row.cost ? costUsed(workspaceTotals, row.cost.currency) : "0";
              return (
                <TableRow key={row.id}>
                  <TableCell role="rowheader" className="font-medium">
                    <span className="block max-w-52 truncate" title={row.name}>{row.name}</span>
                  </TableCell>
                  <TableCell numeric className={cn(row.tokens === null && "text-subtle-foreground")}>
                    {tokensLimit(row.tokens) ?? "No limit"}
                  </TableCell>
                  <TableCell numeric className={cn(row.cost === null && "text-subtle-foreground")}>
                    {costLimit(row.cost) ?? "No limit"}
                  </TableCell>
                  <TableCell>
                    {usage.data && (
                      <div className="space-y-1.5">
                        {row.tokens !== null && (
                          <LimitMeter workspace percent={tokenPercent(usedTokens, row.tokens)} caption={tokenFormat.format(usedTokens) + " tokens"} />
                        )}
                        {row.cost && (
                          <LimitMeter
                            workspace
                            percent={costPercent(usedCost, row.cost.amount)}
                            caption={row.cost.currency + " " + formatCostDecimal(usedCost, 2)}
                          />
                        )}
                      </div>
                    )}
                  </TableCell>
                  <TableCell numeric>
                    <EntityRowMenu name={row.name} items={[
                      { label: "Edit limits", icon: Pencil, opensDialog: true, onSelect: () => setEditor({ kind: "workspace", limits: row }) },
                      { label: "Remove limits", icon: Trash2, opensDialog: true, danger: true, onSelect: () => { setRemoveError(null); setRemoving(row); } },
                    ]} />
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      </TableCard>
      <p className="text-xs text-subtle-foreground">
        Bars turn amber at 80% and red at 100%. Remove asks to confirm, then the Workspace goes back to the installation limit.
      </p>
      {editor && (
        <LimitsDialog
          editor={editor}
          choices={choices}
          rows={rows}
          choicesError={workspaces.isError}
          saveLimits={saveLimits}
          onClose={() => setEditor(null)}
        />
      )}
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(open) => { if (!open && !removePending) setRemoving(null); }}
        title={"Remove the limits for " + removing?.name + "?"}
        description="The Workspace goes back to the installation limit."
        confirmLabel="Remove limits"
        pending={removePending}
        error={removeError}
        onConfirm={() => { if (removing) void removeLimits(removing); }}
      />
    </div>
  );
}

function LimitsDialog({
  editor,
  choices,
  rows,
  choicesError,
  saveLimits,
  onClose,
}: {
  editor: Editor;
  choices: { id: string; name: string }[];
  rows: Map<string, WorkspaceLimits>;
  choicesError: boolean;
  saveLimits: SaveLimits;
  onClose: () => void;
}) {
  const [selected, setSelected] = useState("");
  const [baseline, setBaseline] = useState<Limits | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<Error | null>(null);
  const workspaceId = editor.kind === "installation" ? null : editor.kind === "add" ? selected : editor.limits.id;
  const original = editor.kind === "add" ? rows.get(selected) ?? noLimits : editor.limits;

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const tokens = String(data.get("tokens")).trim();
    const amount = String(data.get("amount")).trim();
    const currency = String(data.get("currency")).trim().toUpperCase();
    if (amount && !currency) {
      setError(new Error("Enter a currency for the cost limit."));
      return;
    }
    const next = { tokens: tokens ? Number(tokens) : null, cost: amount ? { amount, currency } : null };
    setPending(true);
    setError(null);
    try {
      await saveLimits(workspaceId, baseline ?? original, next, setBaseline);
      onClose();
    } catch (failure) {
      setError(failure as Error);
    } finally {
      setPending(false);
    }
  }

  return (
    <AdminFormDialog
      title={editor.kind === "add" ? "Add Workspace limit" : "Edit limits"}
      description={editor.kind === "installation"
        ? "Leave a limit empty for no limit."
        : "Leave a limit empty for no limit. Empty both to go back to the installation limit."}
      pending={pending}
      error={error}
      onClose={onClose}
      onSubmit={onSubmit}
    >
      {editor.kind === "add" && (
        <div className={labelClasses}>
          <label htmlFor="llm-budget-workspace">Workspace</label>
          <FieldSelect
            id="llm-budget-workspace"
            name="workspace"
            className="h-8"
            required
            value={selected}
            onValueChange={(value) => {
              setSelected(value);
              setBaseline(null);
              setError(null);
            }}
            placeholder="Choose a Workspace"
            options={choices.map((workspace) => ({ value: workspace.id, label: workspace.name }))}
          />
        </div>
      )}
      {editor.kind === "add" && choicesError && <ErrorText>Could not load the Workspaces.</ErrorText>}
      <label className={labelClasses}>
        Tokens per month
        <Input key={workspaceId} name="tokens" type="number" min={0} placeholder="No limit" className="h-8 tabular-nums" defaultValue={original.tokens ?? ""} />
      </label>
      <div className={labelClasses}>
        Cost per month
        <div key={workspaceId} className="flex gap-2">
          <Input aria-label="Currency" name="currency" maxLength={3} className="h-8 w-19 shrink-0 uppercase" defaultValue={original.cost?.currency ?? "USD"} />
          <Input aria-label="Amount" name="amount" type="number" min={0} step="any" placeholder="No limit" className="h-8 min-w-0 tabular-nums" defaultValue={original.cost?.amount ?? ""} />
        </div>
        <p className="text-xs font-normal text-subtle-foreground">Only models priced in this currency count.</p>
      </div>
    </AdminFormDialog>
  );
}
