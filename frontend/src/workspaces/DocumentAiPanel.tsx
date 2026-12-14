"use client";

import { useId, useState, type FormEvent, type ReactNode } from "react";

import { useReindexAllDocuments } from "../api/files";
import {
  useSetWorkspaceDocumentAi,
  useWorkspaceDocumentAi,
  type KnobInfo,
  type SettingValue,
  type WorkspaceDocumentAi,
} from "../api/documentAi";
import { allows, type Workspace } from "../api/workspaces";
import { KNOB_GROUPS, KnobControl, knobText } from "../admin/KnobControl";
import { SettingsCard } from "../admin/SettingsSection";
import { Button } from "../components/ui/button";
import { toast } from "../components/ui/sonner";
import { Loading } from "../shell/Loading";
import { SettingsCardHeading, SettingsSaveBar } from "./SettingsCardParts";
import {
  ErrorText,
  Hint,
  checkClasses,
  checkLabelClasses,
} from "./parts";

const INTRO = "Override how this Workspace's documents are chunked and searched. A setting left alone uses the installation's value.";

/**
 * The Workspace's RAG settings (24.1): the chunking and retrieval knobs its owners
 * may override, within the bounds an admin set; every other knob inherits the installation's
 * value. Every member sees the effective values; owners of an active Workspace override them.
 */
export function DocumentAiPanel({ workspace }: { workspace: Workspace }) {
  const settings = useWorkspaceDocumentAi(workspace.id);
  if (settings.isPending) {
    return <Loading />;
  }
  if (settings.isError) {
    return <Hint>Could not load the RAG settings: {settings.error.message}</Hint>;
  }
  if (allows(workspace, "workspace.edit") && workspace.status === "active") {
    return <OwnerForm workspaceId={workspace.id} settings={settings.data} />;
  }
  return (
    <section aria-label="RAG settings" className="flex flex-col gap-5">
      <Hint>{INTRO}</Hint>
      <KnobCards
        settings={settings.data}
        render={(knob) => (
          <KnobRow
            key={knob.key}
            knob={knob}
            settings={settings.data}
            overridden={knob.key in settings.data.overrides}
          >
            {knob.key in settings.data.overrides && (
              <span className="font-mono">{displayValue(knob, settings.data.effective[knob.key])}</span>
            )}
          </KnobRow>
        )}
      />
      <Hint>
        {workspace.status === "active"
          ? "Only owners can override these settings."
          : "The Workspace is archived, so its settings cannot change."}
      </Hint>
    </section>
  );
}

function KnobCards({
  settings,
  render,
}: {
  settings: WorkspaceDocumentAi;
  render: (knob: KnobInfo) => ReactNode;
}) {
  return KNOB_GROUPS.map((group) => {
    const knobs = settings.knobs.filter((knob) => knob.group === group.key);
    if (!knobs.length) return null;

    return (
      <section key={group.key} aria-label={group.title}>
        <SettingsCard>
          <SettingsCardHeading
            title={group.title}
            description={
              group.key === "chunking"
                ? "A change applies to documents indexed from now on; after saving you can re-index the rest."
                : undefined
            }
          />
          <div className="divide-y divide-border">{knobs.map(render)}</div>
        </SettingsCard>
      </section>
    );
  });
}

function displayValue(knob: KnobInfo, value: SettingValue | undefined) {
  const text = knobText(knob, value);
  return knob.kind === "choice" ? text.charAt(0).toUpperCase() + text.slice(1) : text;
}

function KnobRow({
  knob,
  settings,
  overridden,
  controlId,
  children,
}: {
  knob: KnobInfo;
  settings: WorkspaceDocumentAi;
  overridden: boolean;
  controlId?: string;
  children: ReactNode;
}) {
  const bounds = settings.bounds[knob.key];
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-3">
      <div className="min-w-56 flex-1">
        {controlId ? (
          <label htmlFor={controlId} className="font-medium">{knob.label}</label>
        ) : (
          <p className="font-medium">{knob.label}</p>
        )}
        <Hint id={controlId && `${controlId}-description`} className="mt-0.5">{knob.description}</Hint>
        <p className="mt-1 text-xs text-subtle-foreground">
          {overridden ? (
            <span className="font-medium text-primary">This Workspace</span>
          ) : (
            <span>
              Installation value:{" "}
              <span className="font-mono">{displayValue(knob, settings.inherited[knob.key] ?? knob.default)}</span>
            </span>
          )}
          {bounds && ` · Allowed: ${bounds.min} to ${bounds.max}`}
        </p>
      </div>
      {children}
    </div>
  );
}

function OwnerForm({
  workspaceId,
  settings,
}: {
  workspaceId: string;
  settings: WorkspaceDocumentAi;
}) {
  const update = useSetWorkspaceDocumentAi(workspaceId);
  const [overrides, setOverrides] = useState<Record<string, SettingValue>>(
    settings.overrides,
  );
  const reindexAll = useReindexAllDocuments(workspaceId);
  const [reindex, setReindex] = useState(false);

  function toggle(knob: KnobInfo, on: boolean) {
    const next = { ...overrides };
    if (on) {
      next[knob.key] = settings.effective[knob.key] ?? knob.default;
    } else {
      delete next[knob.key];
    }
    setOverrides(next);
  }

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    reindexAll.reset();
    const before = settings.effective;
    update.mutate(
      { version: settings.version, overrides },
      {
        onSuccess: (saved) => {
          toast.success("RAG settings saved.");
          setReindex(
            saved.knobs.some(
              (k) => k.reindex && saved.effective[k.key] !== before[k.key],
            ),
          );
        },
      },
    );
  }

  return (
    <form onSubmit={onSubmit} aria-label="RAG settings" className="flex flex-col gap-5">
      <Hint>{INTRO}</Hint>
      <KnobCards
        settings={settings}
        render={(knob) => (
          <OverrideRow
            key={knob.key}
            knob={knob}
            settings={settings}
            value={overrides[knob.key]}
            onToggle={(on) => toggle(knob, on)}
            onChange={(v) => setOverrides({ ...overrides, [knob.key]: v })}
          />
        )}
      />
      {update.isError && <ErrorText>{update.error.message}</ErrorText>}
      {reindex && (
        <div className="flex flex-col gap-2 rounded-md border border-border px-3 py-2">
          <p role="status" className="text-sm text-muted-foreground">
            The new chunking applies to documents indexed from now on. Re-index
            the Workspace&apos;s documents to apply it to the others?
          </p>
          {reindexAll.isError && (
            <ErrorText>{reindexAll.error.message}</ErrorText>
          )}
          <div className="flex gap-2">
            <Button
              type="button"
              disabled={reindexAll.isPending}
              onClick={() =>
                reindexAll.mutate(undefined, {
                  onSuccess: () => {
                    toast.success("Re-indexing all documents.");
                    setReindex(false);
                  },
                })
              }
            >
              Re-index now
            </Button>
            <Button type="button" onClick={() => setReindex(false)}>
              Not now
            </Button>
          </div>
        </div>
      )}
      <SettingsSaveBar summary={`${Object.keys(overrides).length} settings overridden`}>
        <Button type="submit" variant="primary" disabled={update.isPending}>
          Save RAG settings
        </Button>
      </SettingsSaveBar>
    </form>
  );
}

function OverrideRow({
  knob,
  settings,
  value,
  onToggle,
  onChange,
}: {
  knob: KnobInfo;
  settings: WorkspaceDocumentAi;
  value: SettingValue | undefined;
  onToggle: (on: boolean) => void;
  onChange: (value: SettingValue) => void;
}) {
  const controlId = useId();
  const overridden = value !== undefined;
  const bounds = settings.bounds[knob.key];
  return (
    <KnobRow knob={knob} settings={settings} overridden={overridden} controlId={controlId}>
      <div className="ms-auto flex items-center gap-3 [&_input[type=number]:disabled]:bg-muted [&_select]:capitalize [&_select:disabled]:bg-muted [&_[role=switch]:disabled]:bg-muted">
        <KnobControl
          id={controlId}
          descriptionId={`${controlId}-description`}
          knob={knob}
          value={
            overridden ? value : (settings.inherited[knob.key] ?? knob.default)
          }
          onChange={onChange}
          disabled={!overridden}
          min={bounds?.min}
          max={bounds?.max}
        />
        <label className={checkLabelClasses}>
          <input
            type="checkbox"
            className={checkClasses}
            checked={overridden}
            onChange={(e) => onToggle(e.target.checked)}
            aria-label={`Override ${knob.label}`}
          />
          Override
        </label>
      </div>
    </KnobRow>
  );
}
