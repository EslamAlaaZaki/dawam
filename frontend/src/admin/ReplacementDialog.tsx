import { useId, useState, type ReactNode } from "react";

import { ApiError } from "../api/client";
import type { LlmModel, LlmModelRemoval } from "../api/llm";
import { ConfirmDialog } from "../components/entity/ConfirmDialog";
import { FieldSelect } from "../components/ui/field-select";
import { labelClasses } from "./parts";

export type Role = LlmModel["roles"][number];
export type WorkspaceReplacement = NonNullable<
  LlmModelRemoval["workspace_replacements"]
>[number];

export const ROLE_LABELS: Record<Role, string> = {
  agent: "Agent",
  light: "Light",
  embedding: "Embedding",
  vision: "Vision",
  rerank: "Rerank",
};

/** Every Model Role in display order, as the checkbox lists show them. */
export const ROLE_COLUMNS: { role: Role; label: string }[] = (
  Object.keys(ROLE_LABELS) as Role[]
).map((role) => ({ role, label: ROLE_LABELS[role] }));

/** Vision and rerank are optional: a Workspace losing either model needs no replacement. */
const REPLACEMENT_KEY: Partial<
  Record<Role, "agent_model_id" | "light_model_id" | "embedding_model_id">
> = {
  agent: "agent_model_id",
  light: "light_model_id",
  embedding: "embedding_model_id",
};
const AI_OFF = "ai-off";

/** A Workspace where the model is the default or the only one for these roles. */
export interface AffectedWorkspace {
  id: string;
  name: string;
  roles: Role[];
  internal_only?: boolean;
  active_ai_jobs?: number;
}

export interface Candidate {
  model: LlmModel;
  provider: { internal: boolean };
}

/** The Workspaces a 409 asks for replacements or a refreshed AI jobs confirmation for. */
export function neededWorkspaces(error: Error | null): AffectedWorkspace[] {
  if (
    !(error instanceof ApiError) ||
    (error.code !== "replacement_required" &&
      error.code !== "replacement_not_allowed" &&
      error.code !== "ai_jobs_changed")
  )
    return [];
  const list = (error.details as Record<string, unknown> | null | undefined)
    ?.workspaces;
  return Array.isArray(list) ? (list as AffectedWorkspace[]) : [];
}

/** The one replacement dialog behind unticking a Model Role and removing a model: a
 * picker per affected Workspace and role, offering the tested models that hold the role
 * (internal ones only for an internal-only Workspace), the Workspace's own remaining
 * models included. */
export function ReplacementDialog({
  open,
  onOpenChange,
  title,
  description,
  confirmLabel,
  workspaces,
  candidates,
  excludeId,
  blocked,
  pending,
  error,
  onConfirm,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: ReactNode;
  confirmLabel: string;
  workspaces: AffectedWorkspace[];
  candidates: Candidate[];
  /** The model going away: never offered. */
  excludeId: string;
  /** Why it cannot go ahead at all, e.g. indexed documents; replaces the pickers. */
  blocked?: ReactNode;
  pending?: boolean;
  error?: Error | null;
  onConfirm: (replacements: WorkspaceReplacement[]) => void;
}) {
  const [chosen, setChosen] = useState<Record<string, string>>({});
  const id = useId();
  const key = (w: AffectedWorkspace, role: Role) => `${w.id}:${role}`;
  const turnsAiOff = (w: AffectedWorkspace) =>
    w.roles.includes("agent") && chosen[key(w, "agent")] === AI_OFF;
  const jobsToCancel = workspaces.reduce(
    (sum, w) => sum + (turnsAiOff(w) ? w.active_ai_jobs ?? 0 : 0),
    0,
  );
  const optionsFor = (w: AffectedWorkspace, role: Role) =>
    candidates.filter(
      (c) =>
        c.model.id !== excludeId &&
        c.model.test_ok === true &&
        c.model.roles.includes(role) &&
        (!w.internal_only || c.provider.internal),
    );
  const complete = workspaces.every((w) =>
    w.roles.every((role) => (role === "light" && turnsAiOff(w)) || chosen[key(w, role)]),
  );

  const close = (next: boolean) => {
    if (!next) setChosen({});
    onOpenChange(next);
  };
  const confirm = () =>
    onConfirm(
      workspaces.map((w) => {
        const entry: WorkspaceReplacement = { workspace_id: w.id };
        if (turnsAiOff(w)) entry.confirmed_ai_job_count = w.active_ai_jobs ?? 0;
        for (const role of w.roles) {
          const field = REPLACEMENT_KEY[role];
          if (field && !(role === "light" && turnsAiOff(w))) {
            entry[field] = chosen[key(w, role)] === AI_OFF ? null : chosen[key(w, role)];
          }
        }
        return entry;
      }),
    );

  return (
    <ConfirmDialog
      open={open}
      onOpenChange={close}
      title={title}
      description={description}
      confirmLabel={confirmLabel}
      pending={pending}
      confirmDisabled={Boolean(blocked) || !complete}
      destructive={workspaces.some(turnsAiOff)}
      error={error instanceof ApiError && error.code === "ai_jobs_changed" ? null : error}
      onConfirm={confirm}
    >
      {blocked}
      {!blocked &&
        workspaces.map((w) => (
          <fieldset key={w.id} className="flex flex-col gap-2">
            <legend className="text-sm font-medium">
              {w.name}
              {w.internal_only ? " (internal models only)" : ""}
            </legend>
            {w.roles.map((role) => {
              if (role === "light" && turnsAiOff(w)) return null;
              const roleKey = key(w, role);
              const fieldId = `${id}-${roleKey}`;
              return (
                <div key={role} className={labelClasses}>
                  <label htmlFor={fieldId}>{`${w.name}: ${ROLE_LABELS[role]} model`}</label>
                  <FieldSelect
                    id={fieldId}
                    value={chosen[roleKey] ?? ""}
                    onValueChange={(value) => setChosen({ ...chosen, [roleKey]: value })}
                    placeholder="Choose a model"
                    options={[
                      ...(role === "agent" ? [{ value: AI_OFF, label: "None: turn AI off in these Workspaces" }] : []),
                      ...optionsFor(w, role).map(({ model }) => ({ value: model.id, label: model.name })),
                    ]}
                  />
                </div>
              );
            })}
          </fieldset>
        ))}
      {!blocked && jobsToCancel > 0 && (
        <p className="rounded-md bg-warning-subtle px-3 py-2 text-sm text-warning-strong">
          This cancels {jobsToCancel} AI {jobsToCancel === 1 ? "job that is" : "jobs that are"} queued or running in these Workspaces.
        </p>
      )}
    </ConfirmDialog>
  );
}
