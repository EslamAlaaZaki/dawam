"use client";

import Link from "next/link";
import { useState, type FormEvent } from "react";

import { useAdminWorkspaces } from "../api/adminWorkspaces";
import {
  useLlmProviders,
  useSetLlmModelRoles,
  type LlmModel,
  type LlmModelRole,
  type LlmProvider,
} from "../api/llm";
import {
  formatCost,
  useClearLlmModelPrice,
  useClearWorkspaceBudget,
  useClearWorkspaceCostBudget,
  useLlmBudgets,
  useLlmModelPrices,
  useLlmUsage,
  useSetInstallationBudget,
  useSetInstallationCostBudget,
  useSetLlmModelPrice,
  useSetWorkspaceBudget,
  useSetWorkspaceCostBudget,
  type LlmBudgets,
} from "../api/llmSettings";
import { ConfirmDialog } from "../components/entity/ConfirmDialog";
import { SettingsCard } from "../components/entity/SettingsCard";
import { PageHeader } from "../components/PageHeader";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { toast } from "../components/ui/sonner";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "../components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../components/ui/tabs";
import { cn } from "../lib/utils";
import { Loading } from "../shell/Loading";
import {
  ErrorText,
  NativeSelect,
  TableCard,
  WarningNote,
  labelClasses,
  h3Classes,
} from "./parts";
import {
  ROLE_COLUMNS,
  ReplacementDialog,
  neededWorkspaces,
  type Candidate,
} from "./ReplacementDialog";

/** Model roles, monthly token budgets and AI usage (admins only). */
export function LlmSettingsPage() {
  const [tab, setTab] = useState("roles");
  return (
    <section className="flex min-w-0 flex-col gap-4">
      <PageHeader
        title="AI roles, budgets and usage"
        description="Which roles each model may play, how many tokens each Workspace may use per month, and what was used. Each Workspace's owner chooses its models from these."
      />
      <Tabs value={tab} onValueChange={setTab} className="gap-4">
        <TabsList aria-label="Roles, budgets and usage" className="gap-5 px-0">
          <TabsTrigger value="roles" className="h-9 py-0">Model roles</TabsTrigger>
          <TabsTrigger value="budgets" className="h-9 py-0">Budgets</TabsTrigger>
          <TabsTrigger value="prices" className="h-9 py-0">Prices</TabsTrigger>
          <TabsTrigger value="usage" className="h-9 py-0">Usage</TabsTrigger>
        </TabsList>
        <TabsContent value="roles" forceMount hidden={tab !== "roles"}>
          <ModelRolesSection />
        </TabsContent>
        <TabsContent value="budgets" forceMount hidden={tab !== "budgets"}>
          <BudgetsSection />
        </TabsContent>
        <TabsContent value="prices" forceMount hidden={tab !== "prices"}>
          <PricesSection />
        </TabsContent>
        <TabsContent value="usage" forceMount hidden={tab !== "usage"}>
          <UsageSection />
        </TabsContent>
      </Tabs>
    </section>
  );
}

const EMBEDDING_HINT =
  "Dedicated embedding models usually give better document search";

/** Every registered model with a checkbox per Model Role (any combination). */
function ModelRolesSection() {
  const providers = useLlmProviders();
  if (providers.isPending) {
    return <Loading />;
  }
  if (providers.isError) {
    return <ErrorText>Could not load the models.</ErrorText>;
  }
  const rows = providers.data.flatMap((provider) =>
    provider.models.map((model) => ({ model, provider })),
  );
  return (
    <div className="flex flex-col gap-4">
      <p className="text-muted-foreground">
        A model with no role is offered nowhere. Add models on{" "}
        <Link href="/admin/llm" className="font-medium text-primary hover:underline">
          Language models
        </Link>.
      </p>
      {!rows.some(({ model }) => model.roles.includes("light")) && (
        <WarningNote>
          Injection check degraded: no light model assigned. Retrieved text and
          tool results are screened by built-in rules only.
        </WarningNote>
      )}
      <TableCard>
        <Table aria-label="Model roles table" className="[&_tbody_td]:h-12">
          <TableHeader>
            <TableRow>
              <TableHead className="w-[18%]">Model</TableHead>
              <TableHead className="w-[16%]">Provider</TableHead>
              <TableHead className="w-[18%]">Last test</TableHead>
              {ROLE_COLUMNS.map(({ role, label }) => (
                <TableHead key={role} className="w-[8%] text-center">{label}</TableHead>
              ))}
              <TableHead className="w-[7%]">
                <span className="sr-only">Save</span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.length === 0 && (
              <TableRow>
                <TableCell colSpan={4 + ROLE_COLUMNS.length}>
                  No models registered yet.
                </TableCell>
              </TableRow>
            )}
            {rows.map(({ model, provider }) => (
              <ModelRoleRow
                key={model.id}
                model={model}
                provider={provider}
                candidates={rows}
              />
            ))}
          </TableBody>
        </Table>
      </TableCard>
      {rows.length > 0 && (
        <p className="text-sm text-subtle-foreground">
          A row with unsaved changes is tinted and shows its Save button.
        </p>
      )}
    </div>
  );
}

function ModelRoleRow({
  model,
  provider,
  candidates,
}: {
  model: LlmModel;
  provider: LlmProvider;
  candidates: Candidate[];
}) {
  const save = useSetLlmModelRoles(model.id);
  const [asking, setAsking] = useState(false);
  const needed = neededWorkspaces(save.error);
  const saved = () => {
    setAsking(false);
    toast.success(`Roles of ${model.name} saved.`);
  };
  const [roles, setRoles] = useState<LlmModelRole[]>(model.roles);
  const changed = ROLE_COLUMNS.some(
    ({ role }) => roles.includes(role) !== model.roles.includes(role),
  );
  const mixed =
    roles.includes("embedding") &&
    (roles.includes("agent") || roles.includes("light"));

  function toggle(role: LlmModelRole, on: boolean) {
    save.reset();
    setRoles(
      ROLE_COLUMNS.map((c) => c.role).filter((r) =>
        r === role ? on : roles.includes(r),
      ),
    );
  }

  return (
    <TableRow aria-label={`Roles of ${model.name}`} className={changed ? "bg-muted" : undefined}>
      <TableCell className="whitespace-normal">
        <strong className="font-mono font-medium">{model.name}</strong>
        {mixed && (
          <div role="note" className="text-sm text-muted-foreground">
            {EMBEDDING_HINT}
          </div>
        )}
        {save.isError && !asking && <ErrorText>{save.error.message}</ErrorText>}
        {model.warnings.map((warning) => (
          <WarningNote key={warning}>{warning}</WarningNote>
        ))}
      </TableCell>
      <TableCell>
        {provider.name}{" "}
        <span className="text-xs text-subtle-foreground">
          · {provider.internal ? "Internal" : "External"}
        </span>
      </TableCell>
      <TableCell className="whitespace-normal">
        {model.test_ok === true && <span className="text-success-strong">Passed</span>}
        {model.test_ok === false && (
          <>
            <span className="text-danger-strong">Failed</span>
            {(model.test_error_code || model.test_error) && (
              <p className="text-sm text-muted-foreground">
                {model.test_error_code && <span className="font-mono">({model.test_error_code}) </span>}
                {model.test_error}
              </p>
            )}
          </>
        )}
        {model.test_ok === null && <span className="text-subtle-foreground">Not tested</span>}
      </TableCell>
      {ROLE_COLUMNS.map(({ role, label }) => (
        <TableCell key={role} className="text-center">
          <input
            type="checkbox"
            aria-label={`${label} role of ${model.name}`}
            className="size-4 accent-primary"
            checked={roles.includes(role)}
            onChange={(event) => toggle(role, event.target.checked)}
          />
        </TableCell>
      ))}
      <TableCell>
        {changed && (
          <Button
            type="button"
            size="sm"
            variant="primary"
            aria-label={`Save roles of ${model.name}`}
            disabled={save.isPending}
            onClick={() =>
              save.mutate(
                { roles },
                {
                  onSuccess: saved,
                  onError: (error) =>
                    setAsking(neededWorkspaces(error).length > 0),
                },
              )
            }
          >
            Save
          </Button>
        )}
        <ReplacementDialog
          open={asking}
          onOpenChange={(next) => {
            setAsking(next);
            if (!next) save.reset();
          }}
          title={`Replace ${model.name}?`}
          description="Some Workspaces depend on this model for a role you are removing. Choose what replaces it for each; it is dropped from the others."
          confirmLabel="Replace and save roles"
          workspaces={needed}
          candidates={candidates}
          excludeId={model.id}
          pending={save.isPending}
          error={save.error}
          onConfirm={(workspace_replacements) =>
            save.mutate(
              { roles, workspace_replacements },
              {
                onSuccess: saved,
                onError: (error) =>
                  setAsking(neededWorkspaces(error).length > 0),
              },
            )
          }
        />
      </TableCell>
    </TableRow>
  );
}

function BudgetsSection() {
  return (
    <div className="flex flex-col gap-4">
      <div>
        <h2 className={h3Classes}>Monthly budgets</h2>
        <p className="text-muted-foreground">
          Monthly token and currency budgets for the installation and per
          Workspace. Whichever is reached first stops AI use.
        </p>
      </div>
      <BudgetsPanel />
    </div>
  );
}

function BudgetsPanel() {
  const budgets = useLlmBudgets();
  const workspaces = useAdminWorkspaces();
  const setInstallation = useSetInstallationBudget();
  const setWorkspace = useSetWorkspaceBudget();
  const clear = useClearWorkspaceBudget();
  const setInstallationCost = useSetInstallationCostBudget();
  const setWorkspaceCost = useSetWorkspaceCostBudget();
  const clearCost = useClearWorkspaceCostBudget();
  const [removing, setRemoving] = useState<
    LlmBudgets["workspaces"][number] | null
  >(null);
  if (budgets.isPending) {
    return <Loading />;
  }
  if (budgets.isError) {
    return <ErrorText>Could not load the budgets.</ErrorText>;
  }

  function onInstallation(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const value = String(
      new FormData(event.currentTarget).get("tokens") ?? "",
    ).trim();
    setInstallation.mutate(value ? Number(value) : null);
  }

  function onWorkspace(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setWorkspace.mutate({
      workspaceId: String(data.get("workspace")),
      tokens: Number(data.get("tokens")),
    });
  }

  function onInstallationCost(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const amount = String(data.get("amount") ?? "").trim();
    setInstallationCost.mutate(
      amount
        ? {
            currency: String(data.get("currency")).trim().toUpperCase(),
            amount,
          }
        : null,
    );
  }

  function onWorkspaceCost(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setWorkspaceCost.mutate({
      workspaceId: String(data.get("workspace")),
      budget: {
        currency: String(data.get("currency")).trim().toUpperCase(),
        amount: String(data.get("amount")).trim(),
      },
    });
  }

  const installationCost = budgets.data.installation_monthly_cost_budget;
  const choices = workspaces.data?.pages.flatMap((page) => page.items) ?? [];
  const failure =
    setInstallation.error ??
    setWorkspace.error ??
    setInstallationCost.error ??
    setWorkspaceCost.error ??
    clearCost.error;
  return (
    <div className="flex flex-col gap-3.5">
      <form onSubmit={onInstallation} aria-label="Installation budget">
        <SettingsCard
          title="Installation budget"
          footer={
            <Button type="submit" disabled={setInstallation.isPending}>
              Save installation budget
            </Button>
          }
        >
          <label className={labelClasses}>
            Installation (tokens per month; empty: unlimited)
            <Input
              name="tokens"
              type="number"
              min={0}
              key={budgets.data.installation_monthly_token_budget ?? "none"}
              defaultValue={
                budgets.data.installation_monthly_token_budget ?? ""
              }
            />
          </label>
        </SettingsCard>
      </form>
      {budgets.data.workspaces.length > 0 && (
        <ul
          aria-label="Workspace budgets"
          className="flex max-w-xl flex-col divide-y divide-border rounded-pill border border-border bg-surface-raised"
        >
          {budgets.data.workspaces.map((budget) => (
            <li
              key={budget.workspace_id}
              className="flex flex-wrap items-center justify-between gap-2 px-3 py-2"
            >
              <span className="tabular-nums">
                {budget.workspace_name ?? budget.workspace_id}:{" "}
                {budget.monthly_token_budget.toLocaleString("en")} tokens
              </span>
              <Button
                type="button"
                size="sm"
                onClick={() => setRemoving(budget)}
              >
                Remove budget for {budget.workspace_name ?? budget.workspace_id}
              </Button>
            </li>
          ))}
        </ul>
      )}
      <form onSubmit={onWorkspace} aria-label="Workspace budget">
        <SettingsCard
          title="Workspace budget"
          footer={
            <Button type="submit" disabled={setWorkspace.isPending}>
              Set Workspace budget
            </Button>
          }
        >
          <label className={labelClasses}>
            Workspace
            <NativeSelect name="workspace" required defaultValue="">
              <option value="">Choose a Workspace</option>
              {choices.map((workspace) => (
                <option key={workspace.id} value={workspace.id}>
                  {workspace.name}
                </option>
              ))}
            </NativeSelect>
          </label>
          <label className={labelClasses}>
            Tokens per month
            <Input name="tokens" type="number" min={0} required />
          </label>
        </SettingsCard>
      </form>
      <form
        onSubmit={onInstallationCost}
        aria-label="Installation currency budget"
      >
        <SettingsCard
          title="Installation currency budget"
          description="Only calls on models priced in this currency count. Empty amount: unlimited."
          footer={
            <Button type="submit" disabled={setInstallationCost.isPending}>
              Save installation currency budget
            </Button>
          }
        >
          <label className={labelClasses}>
            Currency (ISO code)
            <Input
              name="currency"
              required
              maxLength={3}
              key={`c-${installationCost?.currency ?? "none"}`}
              defaultValue={installationCost?.currency ?? "USD"}
            />
          </label>
          <label className={labelClasses}>
            Amount per month
            <Input
              name="amount"
              type="number"
              min={0}
              step="any"
              key={`a-${installationCost?.amount ?? "none"}`}
              defaultValue={
                installationCost ? Number(installationCost.amount) : ""
              }
            />
          </label>
        </SettingsCard>
      </form>
      {budgets.data.workspace_cost_budgets.length > 0 && (
        <ul
          aria-label="Workspace currency budgets"
          className="flex max-w-xl flex-col divide-y divide-border rounded-pill border border-border bg-surface-raised"
        >
          {budgets.data.workspace_cost_budgets.map((row) => (
            <li
              key={row.workspace_id}
              className="flex flex-wrap items-center justify-between gap-2 px-3 py-2"
            >
              <span className="tabular-nums">
                {row.workspace_name ?? row.workspace_id}:{" "}
                {Number(row.budget.amount)} {row.budget.currency}
              </span>
              <Button
                type="button"
                size="sm"
                disabled={clearCost.isPending}
                onClick={() => clearCost.mutate(row.workspace_id)}
              >
                Remove currency budget for{" "}
                {row.workspace_name ?? row.workspace_id}
              </Button>
            </li>
          ))}
        </ul>
      )}
      <form onSubmit={onWorkspaceCost} aria-label="Workspace currency budget">
        <SettingsCard
          title="Workspace currency budget"
          footer={
            <Button type="submit" disabled={setWorkspaceCost.isPending}>
              Set Workspace currency budget
            </Button>
          }
        >
          <label className={labelClasses}>
            Workspace
            <NativeSelect name="workspace" required defaultValue="">
              <option value="">Choose a Workspace</option>
              {choices.map((workspace) => (
                <option key={workspace.id} value={workspace.id}>
                  {workspace.name}
                </option>
              ))}
            </NativeSelect>
          </label>
          <label className={labelClasses}>
            Currency (ISO code)
            <Input name="currency" required maxLength={3} defaultValue="USD" />
          </label>
          <label className={labelClasses}>
            Amount per month
            <Input name="amount" type="number" min={0} step="any" required />
          </label>
        </SettingsCard>
      </form>
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(next) => {
          if (!next) {
            clear.reset();
            setRemoving(null);
          }
        }}
        title={`Remove the budget for ${removing?.workspace_name ?? removing?.workspace_id}?`}
        description="The Workspace goes back to the installation budget."
        confirmLabel="Remove budget"
        pending={clear.isPending}
        error={clear.error}
        onConfirm={() =>
          removing &&
          clear.mutate(removing.workspace_id, {
            onSuccess: () => setRemoving(null),
          })
        }
      />
      {failure && <ErrorText>{failure.message}</ErrorText>}
    </div>
  );
}

function PricesSection() {
  const prices = useLlmModelPrices();
  const setPrice = useSetLlmModelPrice();
  const clear = useClearLlmModelPrice();

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    setPrice.mutate(
      {
        model_name: String(data.get("model_name")).trim(),
        currency: String(data.get("currency")).trim().toUpperCase(),
        input_per_million: String(data.get("input")),
        output_per_million: String(data.get("output")),
        cached_input_per_million: String(data.get("cached")),
      },
      { onSuccess: () => form.reset() },
    );
  }

  const failure = setPrice.error ?? clear.error;
  return (
    <div className="flex flex-col gap-4">
      <h2 className={h3Classes}>Model prices</h2>
      <p className="text-muted-foreground">
        Prices per million tokens turn usage into cost. A model without a price
        shows its cost as unknown.
      </p>
      {prices.isPending && <Loading />}
      {prices.isError && <ErrorText>Could not load the prices.</ErrorText>}
      {prices.data && prices.data.prices.length > 0 && (
        <TableCard>
          <Table aria-label="Model prices" className="[&_tbody_td]:h-12">
            <TableHeader>
              <TableRow>
                <TableHead>Model</TableHead>
                <TableHead>Currency</TableHead>
                <TableHead className="text-right">Input</TableHead>
                <TableHead className="text-right">Output</TableHead>
                <TableHead className="text-right">Cached input</TableHead>
                <TableHead />
              </TableRow>
            </TableHeader>
            <TableBody>
              {prices.data.prices.map((row) => (
                <TableRow key={row.model_name}>
                  <TableCell className="font-mono">{row.model_name}</TableCell>
                  <TableCell>{row.currency}</TableCell>
                  <TableCell numeric>
                    {Number(row.input_per_million)}
                  </TableCell>
                  <TableCell numeric>
                    {Number(row.output_per_million)}
                  </TableCell>
                  <TableCell numeric>
                    {Number(row.cached_input_per_million)}
                  </TableCell>
                  <TableCell>
                    <Button
                      type="button"
                      size="sm"
                      disabled={clear.isPending}
                      onClick={() => clear.mutate(row.model_name)}
                    >
                      Remove price of {row.model_name}
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableCard>
      )}
      <form onSubmit={onSubmit} aria-label="Model price">
        <SettingsCard
          title="Set a model price"
          description="Saving a name that is already listed replaces its price."
          footer={
            <Button type="submit" disabled={setPrice.isPending}>
              Save price
            </Button>
          }
        >
          <label className={labelClasses}>
            Model name
            <Input name="model_name" required className="font-mono" />
          </label>
          <label className={labelClasses}>
            Currency (ISO code)
            <Input name="currency" required maxLength={3} defaultValue="USD" />
          </label>
          <label className={labelClasses}>
            Input price per million tokens
            <Input name="input" type="number" min={0} step="any" required />
          </label>
          <label className={labelClasses}>
            Output price per million tokens
            <Input name="output" type="number" min={0} step="any" required />
          </label>
          <label className={labelClasses}>
            Cached input price per million tokens
            <Input name="cached" type="number" min={0} step="any" required />
          </label>
        </SettingsCard>
      </form>
      {failure && <ErrorText>{failure.message}</ErrorText>}
    </div>
  );
}

const compactTokens = new Intl.NumberFormat("en", {
  notation: "compact",
  maximumFractionDigits: 1,
});

function BudgetMeter({
  tokens,
  budget,
  workspace = false,
}: {
  tokens: number;
  budget: number;
  workspace?: boolean;
}) {
  const percent = budget === 0 ? 100 : Math.floor((tokens / budget) * 100);
  const danger = workspace && percent >= 100;
  const warning = workspace && !danger && percent >= 80;
  const caption =
    budget === 0
      ? "0 token budget"
      : workspace
        ? `${percent.toLocaleString("en")}% of ${compactTokens.format(budget)}`
        : `${percent.toLocaleString("en")}% of the ${budget.toLocaleString("en")} budget`;

  return (
    <div className={workspace ? "flex items-center gap-2" : "mt-2 space-y-1.5"}>
      <div aria-hidden className="h-1 min-w-12 flex-1 overflow-hidden rounded-full bg-muted">
        <div
          className={cn("h-full", danger ? "bg-danger" : warning ? "bg-warning" : "bg-primary")}
          style={{ width: `${Math.min(percent, 100)}%` }}
        />
      </div>
      <p
        className={cn(
          "whitespace-nowrap text-xs tabular-nums",
          danger ? "text-danger-strong" : warning ? "text-warning-strong" : "text-subtle-foreground",
        )}
        title={workspace ? `${budget.toLocaleString("en")} tokens` : undefined}
      >
        {caption}
      </p>
    </div>
  );
}

const usageTileClasses = "min-w-40 flex-1 rounded-pill border border-border bg-surface-raised p-4";
const usageValueClasses = "mt-1 text-2xl font-semibold tabular-nums";

function UsageSection() {
  const [month, setMonth] = useState("");
  const usage = useLlmUsage(month || undefined);
  const data = usage.data;

  return (
    <div className="flex flex-col gap-4">
      <label className="flex items-center gap-2 text-muted-foreground">
        Month
        <Input
          className="h-8 w-auto"
          type="month"
          value={month || data?.month || ""}
          onChange={(event) => setMonth(event.target.value)}
        />
      </label>
      {usage.isPending && <Loading />}
      {usage.isError && <ErrorText>Could not load the usage.</ErrorText>}
      {data && (
        <>
          <dl className="flex flex-wrap gap-3">
            <div className={usageTileClasses}>
              <dt className="text-xs text-muted-foreground">Tokens</dt>
              <dd className={usageValueClasses}>
                {data.totals.total_tokens.toLocaleString("en")}
              </dd>
              {data.installation_monthly_token_budget !== null && (
                <dd>
                  <BudgetMeter
                    tokens={data.totals.total_tokens}
                    budget={data.installation_monthly_token_budget}
                  />
                </dd>
              )}
            </div>
            <div className={usageTileClasses}>
              <dt className="text-xs text-muted-foreground">Calls</dt>
              <dd className={usageValueClasses}>{data.totals.calls.toLocaleString("en")}</dd>
            </div>
            <div className={usageTileClasses}>
              <dt className="text-xs text-muted-foreground">Cost</dt>
              <dd className={usageValueClasses}>{formatCost(data.totals.cost)}</dd>
              <dd className="mt-1.5 text-xs text-subtle-foreground">
                Unpriced models count as unknown
              </dd>
            </div>
          </dl>
          <h2 className={`mt-2 ${h3Classes}`}>By Workspace</h2>
          <TableCard>
            <Table aria-label="Usage per Workspace" className="[&_tbody_td]:h-12">
              <TableHeader>
                <TableRow>
                  <TableHead className="w-[30%]">Workspace</TableHead>
                  <TableHead className="w-[16%] text-right">Tokens</TableHead>
                  <TableHead className="w-[12%] text-right">Calls</TableHead>
                  <TableHead className="w-[14%] text-right">Cost</TableHead>
                  <TableHead className="w-[28%]">Budget</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {data.workspaces.map((row) => (
                  <TableRow key={row.workspace_id ?? "none"}>
                    <TableCell className="font-medium">
                      {row.workspace_name ?? "No Workspace"}
                    </TableCell>
                    <TableCell numeric>{row.totals.total_tokens.toLocaleString("en")}</TableCell>
                    <TableCell numeric>{row.totals.calls.toLocaleString("en")}</TableCell>
                    <TableCell numeric>{formatCost(row.totals.cost)}</TableCell>
                    <TableCell>
                      {row.monthly_token_budget === null ? (
                        <span className="text-subtle-foreground">Installation budget</span>
                      ) : (
                        <BudgetMeter tokens={row.totals.total_tokens} budget={row.monthly_token_budget} workspace />
                      )}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableCard>
          <h2 className={`mt-2 ${h3Classes}`}>By user</h2>
          <TableCard>
            <Table aria-label="Usage per user" className="[&_tbody_td]:h-12">
              <TableHeader>
                <TableRow>
                  <TableHead className="w-[30%]">User</TableHead>
                  <TableHead className="w-[16%] text-right">Tokens</TableHead>
                  <TableHead className="w-[12%] text-right">Calls</TableHead>
                  <TableHead className="w-[14%] text-right">Cost</TableHead>
                  <TableHead aria-hidden className="w-[28%]" />
                </TableRow>
              </TableHeader>
              <TableBody>
                {data.users.map((row) => (
                  <TableRow key={row.user_id ?? "none"}>
                    <TableCell className="font-medium">
                      {row.display_name ?? row.email ?? "System"}
                    </TableCell>
                    <TableCell numeric>{row.totals.total_tokens.toLocaleString("en")}</TableCell>
                    <TableCell numeric>{row.totals.calls.toLocaleString("en")}</TableCell>
                    <TableCell numeric>{formatCost(row.totals.cost)}</TableCell>
                    <TableCell aria-hidden />
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableCard>
        </>
      )}
    </div>
  );
}
