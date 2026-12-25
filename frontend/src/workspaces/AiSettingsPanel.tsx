"use client";

import { ChevronDown } from "lucide-react";
import { useId, useState, type FormEvent, type KeyboardEvent, type ReactNode } from "react";

import { SettingsCard } from "../admin/SettingsSection";
import { ApiError } from "../api/client";
import {
  useSetWorkspaceAiSettings,
  useWorkspaceAiSettings,
  type ModelChoice,
  type WorkspaceAiSettings,
  type WorkspaceModel,
} from "../api/workspaceAi";
import { allows, type Workspace } from "../api/workspaces";
import { Badge } from "../components/ui/badge";
import { ConfirmDialog } from "../components/entity/ConfirmDialog";
import { Button } from "../components/ui/button";
import { Checkbox } from "../components/ui/checkbox";
import { FieldSelect } from "../components/ui/field-select";
import { Popover, PopoverContent, PopoverTrigger } from "../components/ui/popover";
import { toast } from "../components/ui/sonner";
import { Switch } from "../components/ui/switch";
import { Loading } from "../shell/Loading";
import { SettingsCardHeading, SettingsSaveBar } from "./SettingsCardParts";
import {
  EMBEDDING_NONE,
  ErrorText,
  Hint,
  labelClasses,
} from "./parts";

const NONE = "";
const AGENT_NONE = "None: AI is off in this Workspace.";
const LIGHT_NONE = "None: the light-role features are off.";
const CHOOSE_AGENT = "Choose an agent model first.";
const VISION_NONE = "None: the self-hosted OCR engine reads scanned pages";
const RERANK_NONE = "None: search results keep their fused order";

const INTERNAL_HINT =
  "Restricts the Workspace to models on internal providers. Switching it asks first; the change is saved with Save.";
const VISION_HINT =
  "Reads the scanned pages of uploaded PDFs. A vision model gets the page images only when the Workspace shares documents (AI privacy); otherwise the self-hosted OCR engine reads them.";
const RERANK_HINT =
  "Reorders the best document-search results by relevance. An external model gets the passages only when the Workspace shares documents (AI privacy).";

/**
 * The Workspace's AI settings (stories 160, 161): its Workspace Models. Every member sees
 * them; owners of an active Workspace choose one or more agent and light models (one of
 * each the default), the embedding, vision and rerank models, from the models an admin
 * enabled per role.
 */
export function AiSettingsPanel({ workspace }: { workspace: Workspace }) {
  const settings = useWorkspaceAiSettings(workspace.id);
  if (settings.isPending) {
    return <Loading />;
  }
  if (settings.isError) {
    // Not an alert: the rest of the page works without it.
    return <Hint>Could not load the AI settings: {settings.error.message}</Hint>;
  }
  return allows(workspace, "workspace.edit") &&
    workspace.status === "active" ? (
    <OwnerForm
      workspaceId={workspace.id}
      settings={settings.data}
      countAiJobs={async () => {
        const { data } = await settings.refetch({ throwOnError: true });
        return data?.active_ai_jobs ?? 0;
      }}
    />
  ) : (
    <section aria-label="AI models" className="flex flex-col gap-5">
      <Chosen settings={settings.data} />
      <Hint>
        {workspace.status === "active"
          ? "Only owners can choose the models."
          : "The Workspace is archived, so its models cannot change."}
      </Hint>
    </section>
  );
}

function Chosen({ settings }: { settings: WorkspaceAiSettings }) {
  return (
    <>
      <InternalCard hint={INTERNAL_HINT}>
        <Badge variant={settings.internal_only ? "success" : "neutral"}>
          {settings.internal_only ? "On" : "Off"}
        </Badge>
      </InternalCard>
      <ModelCard role="agent">
        <ChosenModels models={settings.agent_models} empty={AGENT_NONE} />
      </ModelCard>
      <ModelCard role="light" features={<LightFeatures settings={settings} />}>
        <ChosenModels models={settings.light_models} empty={LIGHT_NONE} />
      </ModelCard>
      <SearchCard>
        <dl className="flex flex-col gap-4 p-5">
          <div>
            <dt className="font-medium">Embedding model</dt>
            <dd>
              {settings.embedding_model?.name ?? EMBEDDING_NONE}
              <Hint className="mt-1">{embeddingHint(settings.embedding_rebuilding)}</Hint>
            </dd>
          </div>
          <div>
            <dt className="font-medium">Vision model</dt>
            <dd>
              {settings.vision_model?.name ?? VISION_NONE}
              <Hint className="mt-1">{VISION_HINT}</Hint>
            </dd>
          </div>
          <div>
            <dt className="font-medium">Rerank model</dt>
            <dd>
              {settings.rerank_model?.name ?? RERANK_NONE}
              <Hint className="mt-1">{RERANK_HINT}</Hint>
            </dd>
          </div>
        </dl>
      </SearchCard>
    </>
  );
}

function ChosenModels({ models, empty }: { models: WorkspaceModel[]; empty: string }) {
  if (!models.length) return <Hint className="px-5 py-3">{empty}</Hint>;

  return (
    <ul className="divide-y divide-border">
      {models.map((model) => (
        <li key={model.id} className="flex items-center justify-between gap-4 px-5 py-3">
          <ModelName model={model} />
          {model.is_default && <Badge variant="neutral">Default</Badge>}
        </li>
      ))}
    </ul>
  );
}

function InternalCard({ hint, children }: { hint: string; children: ReactNode }) {
  const titleId = useId();
  return (
    <section aria-labelledby={titleId}>
      <SettingsCard>
        <SettingsCardHeading id={titleId} title="Internal-only" />
        <div className="flex items-center justify-between gap-4 px-5 py-3">
          <div>
            <p className="font-medium">Use internal providers only</p>
            <Hint className="mt-0.5">{hint}</Hint>
          </div>
          {children}
        </div>
      </SettingsCard>
    </section>
  );
}

function ModelCard({
  role,
  children,
  features,
}: {
  role: "agent" | "light";
  children: ReactNode;
  features?: ReactNode;
}) {
  const titleId = useId();
  return (
    <div role="group" aria-labelledby={titleId}>
      <SettingsCard>
        <SettingsCardHeading
          id={titleId}
          title={role === "agent" ? "Agent models" : "Light models"}
          description={
            role === "agent"
              ? "Check the models the Workspace may use and mark one as the default."
              : "None chosen turns the light-role features off."
          }
        />
        {children}
        {features}
      </SettingsCard>
    </div>
  );
}

function SearchCard({ children }: { children: ReactNode }) {
  return (
    <SettingsCard>
      <SettingsCardHeading
        title="Search and reading"
        description="The models behind document search and scanned pages."
      />
      {children}
    </SettingsCard>
  );
}

function embeddingHint(rebuilding: boolean): string {
  return rebuilding
    ? "The documents are being embedded again with this model. Until that finishes, document search matches text only."
    : "Changing the model embeds indexed documents again in the background; document search matches text only until that finishes.";
}

function ModelName({ model, stale }: { model: ModelChoice; stale?: boolean }) {
  return (
    <span className="flex min-w-0 items-center gap-2">
      <span className="flex min-w-0 flex-col">
        <span className="break-words font-medium">{model.name}{stale ? " (no longer offered)" : ""}</span>{" "}
        <span className="break-words text-xs text-muted-foreground">{model.provider_name}</span>
      </span>
      {!model.internal && <>{" "}<Badge className="shrink-0" variant="warning">External</Badge></>}
    </span>
  );
}

/** The features that run on the light role, each on or off (all off without a light model). */
function LightFeatures({ settings, enabled }: { settings: WorkspaceAiSettings; enabled?: boolean }) {
  return (
    <section aria-label="Light-role features" className="flex flex-col gap-2 border-t border-border bg-surface px-5 py-3">
      <h4 className="text-xs font-medium text-muted-foreground">Light-role features</h4>
      <ul className="flex flex-col gap-2">
        {settings.light_features.map((feature) => (
          <li
            key={feature.key}
            className="flex items-center justify-between gap-3"
          >
            <span className="flex flex-col">
              <span className="text-sm font-medium">{feature.name}</span>
              <span className="text-xs text-muted-foreground">
                {feature.description}
              </span>
            </span>
            <Badge variant={(enabled ?? feature.enabled) ? "success" : "neutral"} className="shrink-0" dot>
              {(enabled ?? feature.enabled) ? "On" : "Off"}
            </Badge>
          </li>
        ))}
      </ul>
    </section>
  );
}

type Pick = { ids: string[]; defaultId: string | null };

function initial(models: WorkspaceModel[]): Pick {
  return {
    ids: models.map((m) => m.id),
    defaultId: models.find((m) => m.is_default)?.id ?? null,
  };
}

/** The choice without its external models, the default moved to what is left. */
function internalOnlyPick(pick: Pick, models: WorkspaceModel[]): Pick {
  const ids = pick.ids.filter(
    (id) => models.find((m) => m.id === id)?.internal ?? true,
  );
  const keep = pick.defaultId !== null && ids.includes(pick.defaultId);
  return { ids, defaultId: keep ? pick.defaultId : (ids[0] ?? null) };
}

/** What an owner may choose for a role, plus chosen models no longer offered. */
function offered(
  internalOnly: boolean,
  choices: ModelChoice[],
  chosen: WorkspaceModel[],
): { model: ModelChoice; stale: boolean }[] {
  const usable = choices.filter((m) => m.internal || !internalOnly);
  // Turning internal-only on drops the external models from the form, so none is stale then.
  const stale = chosen.filter(
    (c) => (c.internal || !internalOnly) && !usable.some((m) => m.id === c.id),
  );
  return [
    ...usable.map((model) => ({ model, stale: false })),
    ...stale.map((model) => ({ model, stale: true })),
  ];
}

function OwnerForm({
  workspaceId,
  settings,
  countAiJobs,
}: {
  workspaceId: string;
  settings: WorkspaceAiSettings;
  countAiJobs: () => Promise<number>;
}) {
  const save = useSetWorkspaceAiSettings(workspaceId);
  const [agent, setAgent] = useState(() => initial(settings.agent_models));
  const [light, setLight] = useState(() => initial(settings.light_models));
  const [internalOnly, setInternalOnly] = useState(settings.internal_only);
  const [confirming, setConfirming] = useState(false);
  const [cancelCount, setCancelCount] = useState(0);
  const [checkingJobs, setCheckingJobs] = useState(false);
  const [jobCountError, setJobCountError] = useState<string>();
  const [embedding, setEmbedding] = useState(
    settings.embedding_model?.id ?? NONE,
  );
  const embeddingChoices = offered(
    internalOnly,
    settings.choices.embedding,
    settings.embedding_model ? [settings.embedding_model] : [],
  );
  const [vision, setVision] = useState(settings.vision_model?.id ?? NONE);
  const visionChoices = offered(
    internalOnly,
    settings.choices.vision,
    settings.vision_model ? [settings.vision_model] : [],
  );
  const [rerank, setRerank] = useState(settings.rerank_model?.id ?? NONE);
  const rerankChoices = offered(
    internalOnly,
    settings.choices.rerank,
    settings.rerank_model ? [settings.rerank_model] : [],
  );
  const aiOff = agent.ids.length === 0;
  const jobCountChanged = save.error instanceof ApiError && save.error.code === "ai_jobs_changed";

  function chooseAgent(next: Pick) {
    setAgent(next);
    if (next.ids.length === 0) {
      setLight(initial([]));
      setVision(NONE);
      setRerank(NONE);
    }
  }

  /** Applies the switch to the form; the new value is saved with the next Save. Turning it
   * on lets go of every external model, so the member picks internal ones in the same save. */
  function applyInternalOnly(next: boolean) {
    setInternalOnly(next);
    setConfirming(false);
    if (!next) {
      // Back to what is saved, so models dropped by an earlier "on" come back.
      chooseAgent(initial(settings.agent_models));
      setLight(initial(settings.agent_models.length ? settings.light_models : []));
      setEmbedding(settings.embedding_model?.id ?? NONE);
      setVision(settings.agent_models.length ? settings.vision_model?.id ?? NONE : NONE);
      setRerank(settings.agent_models.length ? settings.rerank_model?.id ?? NONE : NONE);
      return;
    }
    const internalAgent = internalOnlyPick(agent, settings.agent_models);
    chooseAgent(internalAgent);
    const internalId = (id: string, model: WorkspaceModel | null) =>
      model?.id === id && !model.internal ? NONE : id;
    setEmbedding((id) => internalId(id, settings.embedding_model));
    if (internalAgent.ids.length > 0) {
      setLight((p) => internalOnlyPick(p, settings.light_models));
      setVision((id) => internalId(id, settings.vision_model));
      setRerank((id) => internalId(id, settings.rerank_model));
    }
  }

  function saveModels(confirmedAiJobCount?: number) {
    save
      .mutateAsync({
        internal_only: internalOnly,
        agent_model_ids: agent.ids,
        default_agent_model_id: agent.defaultId,
        light_model_ids: aiOff ? [] : light.ids,
        default_light_model_id: aiOff ? null : light.defaultId,
        embedding_model_id: embedding || null,
        vision_model_id: aiOff ? null : vision || null,
        rerank_model_id: aiOff ? null : rerank || null,
        confirmed_ai_job_count: confirmedAiJobCount,
      })
      .then(
        () => {
          setCancelCount(0);
          toast.success("Saved.");
        },
        (error: unknown) => {
          if (error instanceof ApiError && error.code === "ai_jobs_changed") {
            const details = error.details as { active_ai_jobs?: number } | undefined;
            if (typeof details?.active_ai_jobs === "number") {
              setCancelCount(details.active_ai_jobs);
            }
          }
        },
      );
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (checkingJobs || save.isPending) return;
    setJobCountError(undefined);
    if (aiOff && settings.agent_models.length > 0) {
      setCheckingJobs(true);
      try {
        const count = await countAiJobs();
        if (count > 0) {
          setCancelCount(count);
          return;
        }
      } catch {
        setJobCountError("Could not check for running AI jobs. Try saving again.");
        return;
      } finally {
        setCheckingJobs(false);
      }
    }
    saveModels(aiOff ? 0 : undefined);
  }

  return (
    <form className="flex flex-col gap-5" onSubmit={onSubmit} aria-label="AI models">
      <InternalCard
        hint={
          !internalOnly && !settings.internal_agent_available
            ? "Register and test an internal agent model first."
            : INTERNAL_HINT
        }
      >
        <Switch
          aria-label="Use internal providers only"
          checked={internalOnly}
          disabled={!internalOnly && !settings.internal_agent_available}
          onCheckedChange={() => setConfirming(true)}
        />
      </InternalCard>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={
          internalOnly ? "Turn internal-only off?" : "Turn internal-only on?"
        }
        description={
          internalOnly ? (
            "Data from this Workspace may be sent to external providers."
          ) : (
            <>
              Only internal models are offered and accepted. External models
              chosen now are removed from the form, so choose internal ones
              before you save. An external embedding model is removed too: if
              you choose no internal one, document search matches text only. A
              new embedding model embeds indexed documents again in the
              background, and search matches text only until that finishes. Web
              search uses only internal providers such as SearXNG, in the order
              the admin chose for internal-only Workspaces. An empty list turns
              web access off for this Workspace.
            </>
          )
        }
        confirmLabel={internalOnly ? "Turn off" : "Turn on"}
        onConfirm={() => applyInternalOnly(!internalOnly)}
      />
      <ConfirmDialog
        open={cancelCount > 0}
        onOpenChange={(open) => { if (!open) setCancelCount(0); }}
        title="Turn AI off in this Workspace?"
        description={`This cancels ${cancelCount} AI ${cancelCount === 1 ? "job that is" : "jobs that are"} queued or running in this Workspace. Snapshots, profiling, indexing and DDL keep running.`}
        cancelLabel="Keep the model"
        confirmLabel="Turn AI off and cancel jobs"
        destructive
        pending={save.isPending}
        error={jobCountChanged ? null : save.error}
        onConfirm={() => saveModels(cancelCount)}
      />
      <ModelMultiSelect
        role="agent"
        rows={offered(
          internalOnly,
          settings.choices.agent,
          settings.agent_models,
        )}
        pick={agent}
        onChange={chooseAgent}
        none={AGENT_NONE}
      />
      <ModelMultiSelect
        role="light"
        rows={offered(
          internalOnly,
          settings.choices.light,
          settings.light_models,
        )}
        pick={light}
        onChange={setLight}
        none={LIGHT_NONE}
        disabled={aiOff}
        features={<LightFeatures settings={settings} enabled={!aiOff && light.ids.length > 0} />}
      />
      <SearchCard>
        <div className="flex flex-col gap-4 p-5">
          <ModelSelect
            label="Embedding model"
            value={embedding}
            onChange={setEmbedding}
            choices={embeddingChoices}
            none={EMBEDDING_NONE}
            hint={embeddingHint(settings.embedding_rebuilding)}
          />
          <ModelSelect
            label="Vision model"
            value={aiOff ? NONE : vision}
            onChange={setVision}
            choices={visionChoices}
            none={VISION_NONE}
            hint={aiOff ? CHOOSE_AGENT : VISION_HINT}
            disabled={aiOff}
            markExternal
          />
          <ModelSelect
            label="Rerank model"
            value={aiOff ? NONE : rerank}
            onChange={setRerank}
            choices={rerankChoices}
            none={RERANK_NONE}
            hint={aiOff ? CHOOSE_AGENT : RERANK_HINT}
            disabled={aiOff}
            markExternal
          />
          {internalOnly && <Hint>The Workspace is internal-only: only internal models are offered.</Hint>}
        </div>
      </SearchCard>
      {jobCountError && <ErrorText>{jobCountError}</ErrorText>}
      {save.isError && !jobCountChanged && (
        <ErrorText>
          {save.error instanceof ApiError
            ? save.error.message
            : "Could not save."}
        </ErrorText>
      )}
      <SettingsSaveBar summary="One Save for every model on this tab.">
        <Button type="submit" variant="primary" disabled={checkingJobs || save.isPending}>
          Save
        </Button>
      </SettingsSaveBar>
    </form>
  );
}

function ModelSelect({
  label,
  value,
  onChange,
  choices,
  none,
  hint,
  markExternal,
  disabled,
}: {
  label: string;
  value: string;
  onChange: (id: string) => void;
  choices: ReturnType<typeof offered>;
  none: string;
  hint: string;
  markExternal?: boolean;
  disabled?: boolean;
}) {
  const id = useId();
  const hintId = `${id}-hint`;
  return (
    <div className="flex flex-col gap-1">
      <div className={labelClasses}>
        <label htmlFor={id}>{label}</label>
        <FieldSelect
          id={id}
          value={value}
          aria-describedby={hintId}
          onValueChange={onChange}
          disabled={disabled}
          options={[
            { value: NONE, label: none },
            ...choices.map(({ model, stale }) => ({
              value: model.id,
              label: `${model.name} (${model.provider_name})${markExternal && !model.internal ? " (external)" : ""}${stale ? " (no longer offered)" : ""}`,
            })),
          ]}
        />
      </div>
      <Hint id={hintId} className="text-xs">{hint}</Hint>
    </div>
  );
}

/** One role's choices in the same popover for selection and default assignment. */
function ModelMultiSelect({
  role,
  rows,
  pick,
  onChange,
  none,
  disabled,
  features,
}: {
  role: "agent" | "light";
  rows: ReturnType<typeof offered>;
  pick: Pick;
  onChange: (next: Pick) => void;
  none: string;
  disabled?: boolean;
  features?: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const chosen = rows.filter(({ model }) => pick.ids.includes(model.id));
  const defaultIndex = chosen.findIndex(({ model }) => model.id === pick.defaultId);
  if (defaultIndex > 0) chosen.unshift(...chosen.splice(defaultIndex, 1));

  function toggle(id: string, checked: boolean) {
    const ids = checked ? [...pick.ids, id] : pick.ids.filter((value) => value !== id);
    const keepDefault = pick.defaultId !== null && ids.includes(pick.defaultId);
    onChange({ ids, defaultId: keepDefault ? pick.defaultId : (ids[0] ?? null) });
  }

  function moveFocus(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    const boxes = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="checkbox"]'));
    const row = (event.target as HTMLElement).closest("li");
    const index = boxes.findIndex((box) => row?.contains(box));
    const next = index < 0 ? (event.key === "ArrowDown" ? 0 : boxes.length - 1)
      : (index + (event.key === "ArrowDown" ? 1 : boxes.length - 1)) % boxes.length;
    event.preventDefault();
    boxes[next]?.focus();
  }

  return (
    <ModelCard role={role} features={features}>
      <div className="flex flex-col gap-1 px-5 py-4">
        <label htmlFor={id} className="font-medium">Models</label>
        <Popover open={open && !disabled} onOpenChange={setOpen}>
          <PopoverTrigger asChild>
            <Button
              id={id}
              type="button"
              disabled={disabled}
              aria-describedby={disabled ? `${id}-hint` : undefined}
              className="h-auto min-h-9 w-full justify-between whitespace-normal px-2.5 py-1 text-start font-normal data-[state=open]:border-primary"
              onKeyDown={(event) => {
                if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                  event.preventDefault();
                  setOpen(true);
                }
              }}
            >
              {!disabled && chosen.length > 0 ? (
                <span className="flex min-w-0 flex-wrap gap-1">
                  {chosen.map(({ model }) => (
                    <Badge key={model.id} variant={model.id === pick.defaultId ? "accent" : "neutral"}>
                      {model.name}{model.id === pick.defaultId && " · Default"}
                    </Badge>
                  ))}
                </span>
              ) : <span className="text-muted-foreground">{disabled ? "None" : none}</span>}
              <ChevronDown aria-hidden className="text-muted-foreground" />
            </Button>
          </PopoverTrigger>
          <PopoverContent
            align="start"
            aria-label={role === "agent" ? "Choose agent models" : "Choose light models"}
            className="max-h-72 w-[var(--radix-popover-trigger-width)] overflow-y-auto p-1"
            onKeyDown={moveFocus}
          >
            {rows.length === 0 && <Hint className="p-2">No model is enabled for this role.</Hint>}
            <ul>
              {rows.map(({ model, stale }) => {
                const checked = pick.ids.includes(model.id);
                const isDefault = model.id === pick.defaultId;
                const checkboxId = `${id}-${model.id}`;
                return (
                  <li key={model.id} className="group flex items-center justify-between gap-2 rounded-md px-2 hover:bg-muted focus-within:bg-muted">
                    <label htmlFor={checkboxId} className="flex min-w-0 flex-1 cursor-pointer items-center gap-2 py-2">
                      <Checkbox
                        id={checkboxId}
                        checked={checked}
                        onCheckedChange={(value) => toggle(model.id, value === true)}
                        onKeyDown={(event) => {
                          if (event.key === " ") {
                            event.preventDefault();
                            toggle(model.id, !checked);
                          }
                        }}
                      />
                      <ModelName model={model} stale={stale} />
                    </label>
                    {isDefault ? <Badge variant="accent">Default</Badge> : checked && (
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        className="text-primary opacity-0 group-hover:opacity-100 group-focus-within:opacity-100"
                        aria-label={`Set ${model.name} as default`}
                        onClick={(event) => {
                          event.currentTarget.closest("li")?.querySelector<HTMLButtonElement>('[role="checkbox"]')?.focus();
                          onChange({ ...pick, defaultId: model.id });
                        }}
                      >
                        Set default
                      </Button>
                    )}
                  </li>
                );
              })}
            </ul>
          </PopoverContent>
        </Popover>
        {disabled && <Hint id={`${id}-hint`}>{CHOOSE_AGENT}</Hint>}
      </div>
    </ModelCard>
  );
}
