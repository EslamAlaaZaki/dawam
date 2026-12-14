"use client";

import { useId, useState, type FormEvent, type ReactNode } from "react";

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
import { FieldSelect } from "../components/ui/field-select";
import { toast } from "../components/ui/sonner";
import { Switch } from "../components/ui/switch";
import { Loading } from "../shell/Loading";
import { SettingsCardHeading, SettingsSaveBar } from "./SettingsCardParts";
import {
  ErrorText,
  Hint,
  checkClasses,
  checkLabelClasses,
  labelClasses,
} from "./parts";

const NONE = "";
const VISION_NONE = "None: the self-hosted OCR engine reads scanned pages";
const RERANK_NONE = "None: search results keep their fused order";

const EMBEDDING_NONE = "None: document search matches text only";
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
    <OwnerForm workspaceId={workspace.id} settings={settings.data} />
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
        <ChosenModels models={settings.agent_models} empty="None chosen" />
      </ModelCard>
      <ModelCard role="light" features={<LightFeatures settings={settings} />}>
        <ChosenModels models={settings.light_models} empty="None: the light-role features are off" />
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
function LightFeatures({ settings }: { settings: WorkspaceAiSettings }) {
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
            <Badge variant={feature.enabled ? "success" : "neutral"} className="shrink-0" dot>
              {feature.enabled ? "On" : "Off"}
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
}: {
  workspaceId: string;
  settings: WorkspaceAiSettings;
}) {
  const save = useSetWorkspaceAiSettings(workspaceId);
  const [agent, setAgent] = useState(() => initial(settings.agent_models));
  const [light, setLight] = useState(() => initial(settings.light_models));
  const [internalOnly, setInternalOnly] = useState(settings.internal_only);
  const [confirming, setConfirming] = useState(false);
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

  /** Applies the switch to the form; the new value is saved with the next Save. Turning it
   * on lets go of every external model, so the member picks internal ones in the same save. */
  function applyInternalOnly(next: boolean) {
    setInternalOnly(next);
    setConfirming(false);
    if (!next) {
      // Back to what is saved, so models dropped by an earlier "on" come back.
      setAgent(initial(settings.agent_models));
      setLight(initial(settings.light_models));
      setEmbedding(settings.embedding_model?.id ?? NONE);
      setVision(settings.vision_model?.id ?? NONE);
      setRerank(settings.rerank_model?.id ?? NONE);
      return;
    }
    setAgent((p) => internalOnlyPick(p, settings.agent_models));
    setLight((p) => internalOnlyPick(p, settings.light_models));
    const internalId = (id: string, model: WorkspaceModel | null) =>
      model?.id === id && !model.internal ? NONE : id;
    setEmbedding((id) => internalId(id, settings.embedding_model));
    setVision((id) => internalId(id, settings.vision_model));
    setRerank((id) => internalId(id, settings.rerank_model));
  }

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    save
      .mutateAsync({
        internal_only: internalOnly,
        agent_model_ids: agent.ids,
        default_agent_model_id: agent.defaultId,
        light_model_ids: light.ids,
        default_light_model_id: light.defaultId,
        embedding_model_id: embedding || null,
        vision_model_id: vision || null,
        rerank_model_id: rerank || null,
      })
      .then(
        () => toast.success("Saved."),
        () => {},
      );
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
              search uses only the internal provider (SearXNG), or none when the
              admin set none for internal-only Workspaces.
            </>
          )
        }
        confirmLabel={internalOnly ? "Turn off" : "Turn on"}
        onConfirm={() => applyInternalOnly(!internalOnly)}
      />
      <RoleModels
        role="agent"
        rows={offered(
          internalOnly,
          settings.choices.agent,
          settings.agent_models,
        )}
        pick={agent}
        onChange={setAgent}
      />
      <RoleModels
        role="light"
        rows={offered(
          internalOnly,
          settings.choices.light,
          settings.light_models,
        )}
        pick={light}
        onChange={setLight}
        none="None chosen: the light-role features are off."
        features={<LightFeatures settings={settings} />}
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
            value={vision}
            onChange={setVision}
            choices={visionChoices}
            none={VISION_NONE}
            hint={VISION_HINT}
            markExternal
          />
          <ModelSelect
            label="Rerank model"
            value={rerank}
            onChange={setRerank}
            choices={rerankChoices}
            none={RERANK_NONE}
            hint={RERANK_HINT}
            markExternal
          />
          {internalOnly && <Hint>The Workspace is internal-only: only internal models are offered.</Hint>}
        </div>
      </SearchCard>
      {save.isError && (
        <ErrorText>
          {save.error instanceof ApiError
            ? save.error.message
            : "Could not save."}
        </ErrorText>
      )}
      <SettingsSaveBar summary="One Save for every model on this tab.">
        <Button type="submit" variant="primary" disabled={save.isPending}>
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
}: {
  label: string;
  value: string;
  onChange: (id: string) => void;
  choices: ReturnType<typeof offered>;
  none: string;
  hint: string;
  markExternal?: boolean;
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

/** One role's models: a checkbox per model and a radio marking the default. */
function RoleModels({
  role,
  rows,
  pick,
  onChange,
  none,
  features,
}: {
  role: "agent" | "light";
  rows: { model: ModelChoice; stale: boolean }[];
  pick: Pick;
  onChange: (next: Pick) => void;
  none?: string;
  features?: ReactNode;
}) {
  function toggle(id: string, on: boolean) {
    const ids = on ? [...pick.ids, id] : pick.ids.filter((x) => x !== id);
    const keep = pick.defaultId !== null && ids.includes(pick.defaultId);
    onChange({ ids, defaultId: keep ? pick.defaultId : (ids[0] ?? null) });
  }

  return (
    <ModelCard role={role} features={features}>
      {rows.length === 0 && <Hint className="px-5 py-3">No model is enabled for this role.</Hint>}
      <ul className="divide-y divide-border">
        {rows.map(({ model, stale }) => {
          const chosen = pick.ids.includes(model.id);
          return (
            <li key={model.id} className="flex items-center justify-between gap-4 px-5 py-3">
              <label className="flex min-w-0 items-center gap-3">
                <input
                  type="checkbox"
                  className={`${checkClasses} shrink-0`}
                  checked={chosen}
                  onChange={(event) => toggle(model.id, event.target.checked)}
                />
                <ModelName model={model} stale={stale} />
              </label>
              <label className={`${checkLabelClasses} shrink-0`}>
                <input
                  type="radio"
                  name={`default-${role}`}
                  className={checkClasses}
                  aria-label={`Default ${role} model: ${model.name}`}
                  checked={pick.defaultId === model.id}
                  disabled={!chosen}
                  onChange={() => onChange({ ...pick, defaultId: model.id })}
                />
                Default
              </label>
            </li>
          );
        })}
      </ul>
      {none && pick.ids.length === 0 && <Hint className="border-t border-border px-5 py-3">{none}</Hint>}
    </ModelCard>
  );
}
