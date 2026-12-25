"use client";

import { Shield, TriangleAlert } from "lucide-react";
import { useState, type FormEvent } from "react";

import type { LlmModel, LlmProvider } from "../api/llm";
import { useLlmFallbacks, useSetLlmFallbacks, type LlmFallbackRole } from "../api/llmFallbacks";
import { Button } from "../components/ui/button";
import { toast } from "../components/ui/sonner";
import { Loading } from "../shell/Loading";
import { OrderList } from "./OrderList";
import { ErrorText, WarningNote } from "./parts";
import { SettingsCard } from "./SettingsSection";

const ROLES: { role: LlmFallbackRole; label: string; description: string }[] = [
  { role: "agent", label: "Agent", description: "Answers in the chat and runs the bigger jobs." },
  { role: "light", label: "Light", description: "Short, simple work such as naming a chat." },
];

type PerRole<T> = Partial<Record<LlmFallbackRole, T>>;

function sameOrder(left: string[], right: string[]) {
  return left.length === right.length && left.every((id, index) => id === right[index]);
}

function skippedReason(model: LlmModel | undefined, role: LlmFallbackRole) {
  if (!model) return "it is no longer registered. Take it out.";
  if (!model.roles.includes(role)) return "it no longer has this role. Enable the role on the Models tab, or take it out.";
  if (model.test_ok === false) return "its last test failed. Test it again on the Models tab, or take it out.";
  if (model.test_ok === null) return "it has not been tested. Test it on the Models tab, or take it out.";
}

/** The first model is set in each Workspace. Admins draft and save only the backup orders. */
export function LlmFallbacks({ providers }: { providers: LlmProvider[] }) {
  const fallbacks = useLlmFallbacks();
  const { mutateAsync } = useSetLlmFallbacks();
  const [drafts, setDrafts] = useState<PerRole<string[]>>({});
  const [errors, setErrors] = useState<PerRole<string>>({});
  const [saving, setSaving] = useState(false);

  if (!fallbacks.data) {
    return fallbacks.isError
      ? <ErrorText>Could not load the fallback models: {fallbacks.error.message}</ErrorText>
      : <Loading />;
  }

  const savedRoles = fallbacks.data.roles;
  const models = providers.flatMap((provider) => provider.models.map((model) => ({
    model,
    id: model.id,
    label: model.name,
    internal: provider.internal,
    title: `${model.name} (${provider.name})`,
  })));
  const byId = new Map(models.map((entry) => [entry.id, entry]));
  const orders = ROLES.map(({ role, label, description }) => {
    const saved = savedRoles.find((entry) => entry.role === role)?.model_ids ?? [];
    const ids = drafts[role] ?? saved;
    return { role, label, description, saved, ids };
  });
  const changed = orders.filter(({ ids, saved }) => !sameOrder(ids, saved));

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving || changed.length === 0) return;
    setSaving(true);
    setErrors({});
    const failures: PerRole<string> = {};
    for (const { role, ids } of changed) {
      try {
        await mutateAsync({ role, modelIds: ids });
        setDrafts((previous) => ({ ...previous, [role]: undefined }));
      } catch (error) {
        failures[role] = error instanceof Error ? error.message : "Try again.";
      }
    }
    setErrors(failures);
    setSaving(false);
    if (Object.keys(failures).length === 0) toast.success("Fallback models saved.");
  }

  return (
    <form className="max-w-220" aria-label="Fallback models" onSubmit={save}>
      <SettingsCard
        footer={
          <>
            <p className="flex flex-1 items-start gap-2 text-sm text-muted-foreground">
              <Shield className="mt-0.5 size-4 shrink-0 text-subtle-foreground" aria-hidden />
              <span>
                The next model is tried when one is unavailable or times out, never after a budget or
                policy refusal. Internal-only Workspaces skip external models, and every Workspace
                skips models it does not use.
              </span>
            </p>
            <Button type="submit" variant="primary" className="ms-2" disabled={saving || changed.length === 0}>
              Save
            </Button>
          </>
        }
      >
        <div className="divide-y divide-border">
          {orders.map(({ role, label, description, ids, saved }) => {
            const entries = ids.map((id) => {
              const entry = byId.get(id);
              const reason = skippedReason(entry?.model, role);
              return { ...entry, id, label: entry?.label ?? id, reason, skipped: !!reason };
            });
            return (
              <OrderList
                key={role}
                title={`${label} role`}
                regionLabel={`${label} fallback models`}
                description={description}
                entries={entries}
                candidates={models.filter(({ model, id }) =>
                  model.roles.includes(role) && model.test_ok === true && !ids.includes(id),
                )}
                setOrder={(next) => {
                  setDrafts((previous) => ({ ...previous, [role]: sameOrder(next, saved) ? undefined : next }));
                  setErrors((previous) => ({ ...previous, [role]: undefined }));
                }}
                className="w-110"
                first="The model each Workspace picked"
                emptyText="No backup: if the first model fails, the answer fails."
                placeholder="Add a backup"
                pickerLabel={`Add a backup for the ${role} role`}
                noOptions="No other tested model has this role."
                mono
                disabled={saving}
                notes={entries.map(({ id, label: modelName, reason }) => reason && (
                  <WarningNote key={id}>
                    <span className="flex items-start gap-1.5 wrap-anywhere">
                      <TriangleAlert className="mt-0.5 size-3.5 shrink-0" aria-hidden />
                      <span><span className="font-mono">{modelName}</span> is skipped because {reason}</span>
                    </span>
                  </WarningNote>
                ))}
              />
            );
          })}
        </div>
        {fallbacks.isError && (
          <div className="px-5 pb-4">
            <ErrorText>Could not refresh the fallback models: {fallbacks.error.message}</ErrorText>
          </div>
        )}
        {ROLES.map(({ role, label }) => errors[role] && (
          <div className="px-5 pb-4" key={role}>
            <ErrorText>{label} role: {errors[role]}</ErrorText>
          </div>
        ))}
      </SettingsCard>
    </form>
  );
}
