"use client";

import { Activity, Check, ChevronDown, MoreHorizontal, Pencil, Plus, Trash2 } from "lucide-react";
import { useId, useRef, useState, type ReactNode } from "react";

import {
  useAddLlmModel,
  useCreateLlmProvider,
  useDeleteLlmModel,
  useDeleteLlmProvider,
  useLlmModelUsage,
  useLlmProviderModels,
  useLlmProviders,
  useRemoveLlmModelWithReplacements,
  useLlmSetup,
  useTestLlmModel,
  useUpdateLlmModel,
  useUpdateLlmProvider,
  type LlmModel,
  type LlmModelRole,
  type LlmProvider,
} from "../api/llm";
import { ConfirmDialog } from "../components/entity/ConfirmDialog";
import { EntityFormDialog } from "../components/entity/EntityFormDialog";
import { PageHeader } from "../components/PageHeader";
import { WarningMark } from "../components/WarningMark";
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
  Popover,
  PopoverAnchor,
  PopoverContent,
} from "../components/ui/popover";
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
import { LlmFallbacks } from "./LlmFallbacks";
import { FieldSelect } from "../components/ui/field-select";
import { EmptyState, ErrorText, TableCard, WarningNote, labelClasses } from "./parts";
import {
  ROLE_COLUMNS,
  ROLE_LABELS,
  ReplacementDialog,
  neededWorkspaces,
  type Candidate,
} from "./ReplacementDialog";

function yesNo(value: boolean | null): string {
  return value === null ? "not tested" : value ? "yes" : "no";
}

/** A model with the provider it belongs to: the table's row. */
interface ModelRow {
  model: LlmModel;
  provider: LlmProvider;
}

function ProviderKind({ provider }: { provider: LlmProvider }) {
  return (
    <Badge variant="outline">
      {provider.internal ? "Internal" : "External"}
    </Badge>
  );
}

function ModelsTable({ models }: { models: ModelRow[] }) {
  if (models.length === 0) return <EmptyState>No models yet.</EmptyState>;

  return (
    <TableCard footer={<span>{models.length} models</span>}>
      <Table aria-label="Models">
        <TableHeader>
          <TableRow>
            <TableHead scope="col" className="w-[22%]">Model</TableHead>
            <TableHead scope="col" className="w-[17%]">Provider</TableHead>
            <TableHead scope="col" className="w-[19%]">Roles</TableHead>
            <TableHead scope="col" className="w-[38%]">Test</TableHead>
            <TableHead scope="col" className="w-[4%]">
              <span className="sr-only">Actions</span>
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {models.map((row) => (
            <ModelTableRow key={row.model.id} row={row} models={models} />
          ))}
        </TableBody>
      </Table>
    </TableCard>
  );
}

function ProvidersTable({ providers }: { providers: LlmProvider[] }) {
  if (providers.length === 0) return <EmptyState>No provider is registered yet.</EmptyState>;

  return (
    <TableCard footer={<span>{providers.length} providers</span>}>
      <Table aria-label="Providers">
        <TableHeader>
          <TableRow>
            <TableHead scope="col">Provider</TableHead>
            <TableHead scope="col">Where it runs</TableHead>
            <TableHead scope="col">Base URL</TableHead>
            <TableHead scope="col">Details</TableHead>
            <TableHead scope="col" className="w-[4%]">
              <span className="sr-only">Actions</span>
            </TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {providers.map((provider) => (
            <TableRow key={provider.id} aria-label={`Provider ${provider.name}`}>
              <TableCell className="h-12 font-medium">{provider.name}</TableCell>
              <TableCell className="h-12"><ProviderKind provider={provider} /></TableCell>
              <TableCell mono className="h-12 text-muted-foreground">
                {provider.base_url}
              </TableCell>
              <TableCell className="h-12 text-muted-foreground">
                API key {provider.has_api_key ? "saved" : "not set"} · timeout {provider.timeout_seconds} s
              </TableCell>
              <TableCell className="h-12 text-end">
                <ProviderActions provider={provider} />
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </TableCard>
  );
}

function TestResult({ model }: { model: LlmModel }) {
  if (model.test_ok === false) {
    return (
      <>
        <Badge variant="danger" dot className="bg-transparent px-0 text-sm">
          Failed {model.test_error_code && <span className="font-mono text-xs font-normal">({model.test_error_code})</span>}
        </Badge>
        <p className="mt-0.5 text-sm text-muted-foreground">{model.test_error}</p>
      </>
    );
  }
  if (model.test_ok) {
    return (
      <>
        <Badge variant="success" dot className="bg-transparent px-0 text-sm">Passed</Badge>
        <p className="mt-0.5 text-sm text-muted-foreground">
          Tool calling: {yesNo(model.tool_calling)} · streaming:{" "}
          {yesNo(model.streaming)} · JSON schema: {yesNo(model.json_schema)} ·
          context window: {model.context_window ?? "unknown"}
          {model.embedding_dimension !== null &&
            ` · dimension: ${model.embedding_dimension}`}
          {model.dimension_warning && (
            <WarningMark message={model.dimension_warning} />
          )}
          {model.reasoning.enabled &&
            ` · reasoning: ${model.reasoning.show ? "shown" : "hidden"}`}
        </p>
      </>
    );
  }
  return <p className="text-sm text-subtle-foreground">Not tested yet</p>;
}

/** Why a model may not suit its roles: shown under the test result and, right after
 * "Test connection", with the Ollama `num_ctx` hint that only that call returns. */
function ModelWarnings({ warnings }: { warnings: string[] }) {
  return (
    <>
      {warnings.map((warning) => (
        <WarningNote key={warning}>{warning}</WarningNote>
      ))}
    </>
  );
}

export function LlmProvidersPage() {
  const providers = useLlmProviders();
  const setup = useLlmSetup();
  const [tab, setTab] = useState("models");
  const [addingProvider, setAddingProvider] = useState(false);
  const [addingModel, setAddingModel] = useState(false);
  const list = providers.data ?? [];
  const models: ModelRow[] = list.flatMap((provider) =>
    provider.models.map((model) => ({ model, provider })),
  );

  return (
    <section className="flex min-w-0 flex-col gap-4">
      <PageHeader
        title="Language models"
        description="The providers and models that DAWAM AI features run on."
        actions={
          <>
            <Button onClick={() => setAddingProvider(true)}>
              <Plus aria-hidden />
              Add provider
            </Button>
            <Button
              variant="primary"
              disabled={list.length === 0}
              onClick={() => setAddingModel(true)}
            >
              <Plus aria-hidden />
              Add model
            </Button>
          </>
        }
      />
      {setup.data?.complete && !setup.data.has_internal_agent_model && (
        <p
          role="status"
          className="rounded-pill border border-warning/40 bg-warning-subtle px-3 py-2.5 text-warning-strong"
        >
          No internal agent model is registered: new Workspaces will default to
          not internal-only.
        </p>
      )}
      <Tabs value={tab} onValueChange={setTab} className="gap-4">
        <TabsList aria-label="Language models" className="gap-5 px-0">
          <TabsTrigger value="models" className="h-9 py-0">
            Models <span className="ms-1 font-normal text-subtle-foreground">{models.length}</span>
          </TabsTrigger>
          <TabsTrigger value="providers" className="h-9 py-0">
            Providers <span className="ms-1 font-normal text-subtle-foreground">{list.length}</span>
          </TabsTrigger>
          <TabsTrigger value="fallbacks" className="h-9 py-0">Fallback models</TabsTrigger>
        </TabsList>
        {providers.isPending && <Loading />}
        {providers.isError && (
          <ErrorText>Could not load the providers: {providers.error.message}</ErrorText>
        )}
        {providers.isSuccess && (
          <>
            <TabsContent value="models" forceMount hidden={tab !== "models"}>
              <ModelsTable models={models} />
            </TabsContent>
            <TabsContent value="providers" forceMount hidden={tab !== "providers"}>
              <ProvidersTable providers={list} />
            </TabsContent>
            <TabsContent value="fallbacks" forceMount hidden={tab !== "fallbacks"}>
              <div className="flex flex-col gap-4">
                <LlmFallbacks providers={list} />
              </div>
            </TabsContent>
          </>
        )}
      </Tabs>
      <ProviderDialog open={addingProvider} onOpenChange={setAddingProvider} />
      <AddModelDialog
        providers={list}
        open={addingModel}
        onOpenChange={setAddingModel}
      />
    </section>
  );
}

/** The provider fields, for both adding and editing; an empty key keeps the saved one. */
function ProviderFields({ provider }: { provider?: LlmProvider }) {
  return (
    <>
      <label className={labelClasses}>
        Name
        <Input name="name" defaultValue={provider?.name ?? ""} required />
      </label>
      <div className={labelClasses}>
        <label htmlFor="llm-provider-type">Type</label>
        <FieldSelect
          id="llm-provider-type"
          name="adapter"
          defaultValue={provider?.adapter ?? "openai_compatible"}
          options={[
            { value: "openai_compatible", label: "OpenAI-compatible (vLLM, Ollama, OpenAI, ...)" },
            { value: "anthropic", label: "Anthropic (Claude)" },
            { value: "azure_openai", label: "Azure OpenAI" },
            { value: "gemini", label: "Google Gemini (API or Vertex AI)" },
            { value: "bedrock", label: "AWS Bedrock" },
          ]}
        />
      </div>
      <label className={labelClasses}>
        Base URL (with its version prefix, e.g. http://vllm:8000/v1 or
        https://api.anthropic.com/v1)
        <Input
          name="base_url"
          type="url"
          defaultValue={provider?.base_url ?? ""}
          required
        />
      </label>
      <label className={labelClasses}>
        API key (optional)
        <Input
          name="api_key"
          type="password"
          autoComplete="off"
          placeholder={
            provider?.has_api_key ? "Saved: leave empty to keep it" : ""
          }
        />
      </label>
      <div className={labelClasses}>
        <label htmlFor="llm-provider-location">Where it runs</label>
        <FieldSelect
          id="llm-provider-location"
          name="internal"
          defaultValue={provider?.internal === false ? "false" : "true"}
          options={[
            { value: "true", label: "Internal: inside your own infrastructure" },
            { value: "false", label: "External: a third-party service" },
          ]}
        />
      </div>
      <label className={labelClasses}>
        Timeout (seconds)
        <Input
          name="timeout_seconds"
          type="number"
          min={1}
          max={600}
          defaultValue={provider?.timeout_seconds ?? 60}
          required
        />
      </label>
    </>
  );
}

function providerBody(form: FormData) {
  const apiKey = String(form.get("api_key") ?? "");
  return {
    name: String(form.get("name") ?? "").trim(),
    adapter: String(form.get("adapter") ?? "openai_compatible"),
    base_url: String(form.get("base_url") ?? "").trim(),
    api_key: apiKey || undefined,
    internal: form.get("internal") === "true",
    timeout_seconds: Number(form.get("timeout_seconds")),
  };
}

/** Add a provider, or (given one) edit it. */
function ProviderDialog({
  provider,
  open,
  onOpenChange,
}: {
  provider?: LlmProvider;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const create = useCreateLlmProvider();
  const update = useUpdateLlmProvider(provider?.id ?? "");
  const save = provider ? update : create;

  function onSubmit(form: FormData) {
    const body = providerBody(form);
    save.mutate(body, {
      onSuccess: () => {
        toast.success(
          provider ? `${body.name} updated.` : `${body.name} added.`,
        );
        onOpenChange(false);
      },
    });
  }

  return (
    <EntityFormDialog
      open={open}
      onOpenChange={(next) => {
        if (!next) save.reset();
        onOpenChange(next);
      }}
      title={provider ? "Edit provider" : "Add a provider"}
      description={
        provider
          ? provider.name
          : "Register a service that serves language models."
      }
      submitLabel={provider ? "Save" : "Add provider"}
      onSubmit={onSubmit}
      pending={save.isPending}
      error={save.error}
    >
      <ProviderFields provider={provider} />
    </EntityFormDialog>
  );
}

function RowActionsMenu({
  name,
  onEdit,
  onRemove,
  removeLabel,
  children,
}: {
  name: string;
  onEdit: () => void;
  onRemove: () => void;
  removeLabel: string;
  children?: ReactNode;
}) {
  const menuTrigger = useRef<HTMLButtonElement>(null);
  const openingDialog = useRef(false);

  function openDialog(action: () => void) {
    // Let the dialog remember the menu trigger as its opener without the menu
    // taking focus back from the dialog as it closes.
    openingDialog.current = true;
    menuTrigger.current?.focus();
    action();
  }

  return (
    <DropdownMenu modal={false}>
      <DropdownMenuTrigger asChild>
        <Button
          ref={menuTrigger}
          type="button"
          variant="ghost"
          size="icon"
          className="size-7 aria-expanded:bg-muted"
          aria-label={`Actions for ${name}`}
        >
          <MoreHorizontal aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="end"
        className="min-w-48 rounded-pill"
        sideOffset={0}
        onCloseAutoFocus={(event) => {
          if (openingDialog.current) {
            event.preventDefault();
            openingDialog.current = false;
          }
        }}
      >
        <DropdownMenuItem onSelect={() => openDialog(onEdit)}>
          <Pencil aria-hidden className="text-foreground!" />
          Edit
        </DropdownMenuItem>
        {children}
        <DropdownMenuSeparator />
        <DropdownMenuItem variant="danger" onSelect={() => openDialog(onRemove)}>
          <Trash2 aria-hidden />
          {removeLabel}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function ProviderActions({ provider }: { provider: LlmProvider }) {
  const remove = useDeleteLlmProvider();
  const [editing, setEditing] = useState(false);
  const [removing, setRemoving] = useState(false);
  return (
    <>
      <RowActionsMenu
        name={provider.name}
        onEdit={() => setEditing(true)}
        onRemove={() => setRemoving(true)}
        removeLabel="Remove provider"
      />
      <ProviderDialog
        provider={provider}
        open={editing}
        onOpenChange={setEditing}
      />
      <ConfirmDialog
        open={removing}
        onOpenChange={(next) => {
          if (!next) remove.reset();
          setRemoving(next);
        }}
        title={`Remove ${provider.name}?`}
        description="The provider and all its models are removed."
        confirmLabel="Remove provider"
        pending={remove.isPending}
        error={remove.error}
        onConfirm={() =>
          remove.mutate(provider.id, { onSuccess: () => setRemoving(false) })
        }
      />
    </>
  );
}

function ModelTableRow({
  row: { model, provider },
  models,
}: {
  row: ModelRow;
  models: ModelRow[];
}) {
  const test = useTestLlmModel();
  const [editing, setEditing] = useState(false);
  const [removing, setRemoving] = useState(false);
  return (
    <TableRow aria-label={`Model ${model.name}`}>
      <TableCell className="h-12 py-3 align-top whitespace-normal">
        <span className="font-mono font-medium">{model.name}</span>
        {model.limited && (
          <div className="text-sm text-muted-foreground">
            Limited: no native tool calling
          </div>
        )}
      </TableCell>
      <TableCell className="h-12 py-3 align-top">
        <div className="mb-1">{provider.name}</div>
        <ProviderKind provider={provider} />
      </TableCell>
      <TableCell className="h-12 py-3 align-top">
        {model.roles.length > 0 ? (
          <div className="flex flex-wrap gap-1">
            {model.roles.map((role) => (
              <Badge key={role} variant="outline">{ROLE_LABELS[role]}</Badge>
            ))}
          </div>
        ) : (
          <span className="text-subtle-foreground">None yet</span>
        )}
      </TableCell>
      <TableCell className="h-12 py-3 align-top whitespace-normal">
        <TestResult model={model} />
        <div className="mt-1 space-y-1 empty:hidden">
          <ModelWarnings warnings={model.warnings} />
          {test.isError && <ErrorText>{test.error.message}</ErrorText>}
          {test.data && (
            <ModelWarnings
              warnings={test.data.warnings.filter(
                (warning) => !model.warnings.includes(warning),
              )}
            />
          )}
        </div>
      </TableCell>
      <TableCell className="h-12 py-3 text-end align-top">
        <RowActionsMenu
          name={model.name}
          onEdit={() => setEditing(true)}
          onRemove={() => setRemoving(true)}
          removeLabel="Remove model"
        >
          <DropdownMenuItem
            disabled={test.isPending}
            onSelect={() => test.mutate(model.id)}
          >
            <Activity aria-hidden className="text-foreground!" />
            Test connection
          </DropdownMenuItem>
        </RowActionsMenu>
        <EditModelDialog model={model} open={editing} onOpenChange={setEditing} />
        <RemoveModelDialog
          model={model}
          providerName={provider.name}
          candidates={models}
          open={removing}
          onOpenChange={setRemoving}
        />
      </TableCell>
    </TableRow>
  );
}

/** Asks before removing a model. Where it is a Workspace's default or only model for a
 * role, a replacement is chosen per Workspace and role in the shared replacement dialog;
 * elsewhere it just goes. */
function RemoveModelDialog({
  model,
  providerName,
  candidates,
  open,
  onOpenChange,
}: {
  model: LlmModel;
  providerName: string;
  candidates: Candidate[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const usage = useLlmModelUsage(model.id, { enabled: open });
  const remove = useDeleteLlmModel();
  const replace = useRemoveLlmModelWithReplacements(model.id);
  const indexed = usage.data?.indexed_workspaces ?? [];
  const inUse = usage.data?.in_use ?? false;
  const workspaces =
    neededWorkspaces(replace.error).length > 0
      ? neededWorkspaces(replace.error)
      : (usage.data?.workspaces ?? []);

  const close = (next: boolean) => {
    if (!next) {
      remove.reset();
      replace.reset();
    }
    onOpenChange(next);
  };
  const done = { onSuccess: () => close(false) };

  return (
    <ReplacementDialog
      open={open}
      onOpenChange={close}
      title={`Remove ${model.name}?`}
      description={
        inUse
          ? "Some Workspaces depend on this model. Choose what replaces it for each; it is removed from the others."
          : `The model is removed from ${providerName}.`
      }
      confirmLabel="Remove model"
      workspaces={workspaces}
      candidates={candidates}
      excludeId={model.id}
      blocked={
        indexed.length > 0 ? (
          <p role="alert" className="text-sm">
            Documents in {indexed.map((w) => w.name).join(", ")} are indexed
            with this model, so it cannot be removed.
          </p>
        ) : undefined
      }
      pending={usage.isLoading || remove.isPending || replace.isPending}
      error={remove.error ?? replace.error ?? usage.error}
      onConfirm={(replacements) =>
        inUse
          ? replace.mutate({ workspace_replacements: replacements }, done)
          : remove.mutate(model.id, done)
      }
    />
  );
}

function ContextWindowField({ model }: { model?: LlmModel }) {
  return (
    <label className={labelClasses}>
      Context window in tokens (empty: ask the server)
      <Input
        name="context_window"
        type="number"
        min={1}
        defaultValue={model?.context_window ?? ""}
      />
    </label>
  );
}

function contextWindow(form: FormData): number | undefined {
  const window = String(form.get("context_window") ?? "").trim();
  return window ? Number(window) : undefined;
}

/** The thinking settings of a reasoning model: whether it is one, and whether members
 * see the reasoning (they pick the effort in the chat). Off: nothing special is sent to the model. */
function ReasoningFields({ model }: { model: LlmModel }) {
  const [enabled, setEnabled] = useState(model.reasoning.enabled);
  return (
    <fieldset className="flex flex-col gap-3">
      <legend className="text-sm font-medium">Reasoning</legend>
      <label className="flex items-center gap-2 text-sm font-medium">
        <input
          name="reasoning_enabled"
          type="checkbox"
          className="size-4 accent-primary"
          checked={enabled}
          onChange={(event) => setEnabled(event.target.checked)}
        />
        This is a reasoning model
      </label>
      {enabled && (
        <>
          <label className="flex items-center gap-2 text-sm font-medium">
            <input
              name="reasoning_show"
              type="checkbox"
              className="size-4 accent-primary"
              defaultChecked={model.reasoning.show}
            />
            Show the reasoning to members (off: hidden, still counted)
          </label>
        </>
      )}
    </fieldset>
  );
}

function reasoningSettings(form: FormData, previous: LlmModel["reasoning"]) {
  const enabled = form.get("reasoning_enabled") !== null;
  if (!enabled) {
    return { ...previous, enabled: false };
  }
  // Members pick the effort in the chat; the stored effort and budget stay as they were.
  return {
    ...previous,
    enabled: true,
    show: form.get("reasoning_show") !== null,
  };
}

function AddModelDialog({
  providers,
  open,
  onOpenChange,
}: {
  providers: LlmProvider[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const [providerId, setProviderId] = useState("");
  const chosen = providerId || providers[0]?.id || "";
  const add = useAddLlmModel(chosen);
  const [name, setName] = useState("");
  const [missing, setMissing] = useState(false);
  const [roles, setRoles] = useState<LlmModelRole[]>([]);
  const [noRole, setNoRole] = useState(false);

  function onSubmit(form: FormData) {
    const body = {
      name: name.trim(),
      context_window: contextWindow(form),
      roles,
    };
    if (!body.name || roles.length === 0) {
      setMissing(!body.name);
      setNoRole(roles.length === 0);
      return;
    }
    add.mutate(body, {
      onSuccess: () => {
        toast.success(`${body.name} added.`);
        onOpenChange(false);
      },
    });
  }

  return (
    <EntityFormDialog
      open={open}
      onOpenChange={(next) => {
        if (!next) {
          add.reset();
          setName("");
          setMissing(false);
          setRoles([]);
          setNoRole(false);
        }
        onOpenChange(next);
      }}
      title="Add a model"
      description="Register a model on one of the providers and choose the roles it fills."
      submitLabel="Add model"
      onSubmit={onSubmit}
      pending={add.isPending}
      error={add.error}
    >
      <div className={labelClasses}>
        <label htmlFor="llm-model-provider">Provider</label>
        <FieldSelect
          id="llm-model-provider"
          value={chosen}
          onValueChange={(value) => {
            setProviderId(value);
            setName("");
          }}
          options={providers.map((provider) => ({ value: provider.id, label: provider.name }))}
        />
      </div>
      <ModelNamePicker
        key={chosen}
        providerId={chosen}
        open={open}
        value={name}
        onChange={(next) => {
          setName(next);
          setMissing(false);
        }}
      />
      {missing && <ErrorText>Choose or type a model name.</ErrorText>}
      <ContextWindowField />
      <fieldset className="flex flex-col gap-2">
        <legend className="text-sm font-medium">Roles</legend>
        <div className="flex flex-wrap gap-4">
          {ROLE_COLUMNS.map(({ role, label }) => (
            <label key={role} className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                className="size-4 accent-primary"
                checked={roles.includes(role)}
                onChange={(event) => {
                  setNoRole(false);
                  setRoles(
                    ROLE_COLUMNS.map((c) => c.role).filter((r) =>
                      r === role ? event.target.checked : roles.includes(r),
                    ),
                  );
                }}
              />
              {label}
            </label>
          ))}
        </div>
        {noRole && <ErrorText>Choose at least one role.</ErrorText>}
      </fieldset>
    </EntityFormDialog>
  );
}

/** The model name: a dropdown of what the provider offers (already registered
 * names disabled), or a plain text field when listing fails or is unsupported. */
function ModelNamePicker({
  providerId,
  open,
  value,
  onChange,
}: {
  providerId: string;
  open: boolean;
  value: string;
  onChange: (name: string) => void;
}) {
  const listing = useLlmProviderModels(providerId, { enabled: open });

  if (listing.isPending && listing.fetchStatus !== "idle") {
    return (
      <p className="text-sm text-muted-foreground">
        Loading the provider's models…
      </p>
    );
  }
  const data = listing.data;
  if (listing.isError || !data || !data.supported || data.error) {
    const reason = listing.isError
      ? "The provider's models could not be listed."
      : data?.error
        ? `The provider's models could not be listed: ${data.error}`
        : "This provider cannot list its models.";
    return (
      <>
        <label className={labelClasses}>
          Model name
          <Input
            value={value}
            onChange={(event) => onChange(event.target.value)}
          />
        </label>
        <p role="status" className="text-sm text-muted-foreground">
          {reason} Type the name instead.
        </p>
      </>
    );
  }
  return (
    <ModelCombobox models={data.models} value={value} onChange={onChange} />
  );
}

/** A dropdown of the provider's models that filters as you type in it. */
function ModelCombobox({
  models,
  value,
  onChange,
}: {
  models: { name: string; registered: boolean }[];
  value: string;
  onChange: (name: string) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(-1);
  const listId = useId();
  const anchor = useRef<HTMLDivElement>(null);

  const needle = query.trim().toLowerCase();
  const shown = needle
    ? models.filter((m) => m.name.toLowerCase().includes(needle))
    : models;

  function openList() {
    setQuery("");
    setActive(models.findIndex((m) => m.name === value));
    setExpanded(true);
  }
  function choose(name: string) {
    onChange(name);
    setExpanded(false);
  }
  function move(step: number) {
    if (!expanded) return openList();
    let next = active;
    for (let i = 0; i < shown.length; i++) {
      next = (next + step + shown.length) % shown.length;
      if (!shown[next]?.registered) return setActive(next);
    }
  }

  return (
    <Popover open={expanded} onOpenChange={setExpanded}>
      <label className={labelClasses}>
        Model name
        <PopoverAnchor asChild>
          <div ref={anchor} className="relative">
            <Input
              role="combobox"
              aria-expanded={expanded}
              aria-controls={listId}
              aria-autocomplete="list"
              aria-activedescendant={
                expanded && active >= 0 ? `${listId}-${active}` : undefined
              }
              autoComplete="off"
              className="pe-8"
              placeholder={
                expanded ? value || "Search models" : "Choose a model"
              }
              value={expanded ? query : value}
              onClick={() => !expanded && openList()}
              onChange={(event) => {
                setQuery(event.target.value);
                setActive(-1);
                setExpanded(true);
              }}
              onKeyDown={(event) => {
                if (event.key === "ArrowDown") {
                  event.preventDefault();
                  move(1);
                } else if (event.key === "ArrowUp") {
                  event.preventDefault();
                  move(-1);
                } else if (event.key === "Enter" && expanded) {
                  event.preventDefault();
                  const pick = shown[active];
                  if (pick && !pick.registered) choose(pick.name);
                }
              }}
            />
            <ChevronDown
              aria-hidden
              className="pointer-events-none absolute end-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
            />
          </div>
        </PopoverAnchor>
      </label>
      <PopoverContent
        align="start"
        sideOffset={4}
        className="w-(--radix-popover-trigger-width) p-1"
        onOpenAutoFocus={(event) => event.preventDefault()}
        onCloseAutoFocus={(event) => event.preventDefault()}
        onInteractOutside={(event) => {
          if (
            event.target instanceof Node &&
            anchor.current?.contains(event.target)
          )
            event.preventDefault();
        }}
      >
        <ul
          id={listId}
          role="listbox"
          aria-label="Models"
          className="max-h-64 overflow-y-auto"
        >
          {shown.length === 0 && (
            <li className="px-2 py-1.5 text-sm text-muted-foreground">
              No models match
            </li>
          )}
          {shown.map((m, i) => (
            <li
              key={m.name}
              id={`${listId}-${i}`}
              role="option"
              aria-selected={m.name === value}
              aria-disabled={m.registered || undefined}
              className={cn(
                "flex cursor-default items-center justify-between gap-2 rounded-md px-2 py-1.5 text-sm",
                i === active && "bg-muted",
                m.registered && "opacity-60",
              )}
              onMouseDown={(event) => event.preventDefault()}
              onMouseEnter={() => !m.registered && setActive(i)}
              onClick={() => !m.registered && choose(m.name)}
            >
              {m.registered ? `${m.name} (already added)` : m.name}
              {m.name === value && (
                <Check className="size-4 shrink-0 text-primary" aria-hidden />
              )}
            </li>
          ))}
        </ul>
      </PopoverContent>
    </Popover>
  );
}

function EditModelDialog({
  model,
  open,
  onOpenChange,
}: {
  model: LlmModel;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const update = useUpdateLlmModel(model.id);

  function onSubmit(form: FormData) {
    update.mutate(
      {
        context_window: contextWindow(form),
        reasoning: reasoningSettings(form, model.reasoning),
      },
      {
        onSuccess: () => {
          toast.success(`${model.name} updated.`);
          onOpenChange(false);
        },
      },
    );
  }

  return (
    <EntityFormDialog
      open={open}
      onOpenChange={(next) => {
        if (!next) update.reset();
        onOpenChange(next);
      }}
      title="Edit model"
      description="Only the context window and the reasoning settings can change."
      submitLabel="Save"
      onSubmit={onSubmit}
      pending={update.isPending}
      error={update.error}
    >
      <label className={labelClasses}>
        Model name
        <Input value={model.name} readOnly />
      </label>
      <ContextWindowField model={model} />
      <ReasoningFields model={model} />
    </EntityFormDialog>
  );
}
