"use client";

import { Info } from "lucide-react";
import { useId, useState, type FormEvent } from "react";

import {
  useInstallationDocumentAi,
  useReindexEverywhere,
  useSetInstallationDocumentAi,
  type InstallationDocumentAi,
  type KnobInfo,
  type SettingValue,
} from "../api/documentAi";
import { useMe } from "../api/queries";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { toast } from "../components/ui/sonner";
import {
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from "../components/ui/tabs";
import { Loading } from "../shell/Loading";
import { KNOB_GROUPS, KnobControl, parseNumber } from "./KnobControl";
import { ErrorText } from "./parts";
import { SettingsCard, SettingsPageHeading } from "./SettingsSection";

type BoundsDraft = Record<string, { min: SettingValue; max: SettingValue }>;

/**
 * The installation's Document AI settings (24.1): every knob of the RAG pipeline, and for
 * each knob Workspace owners may override, the range they may choose in. Admins only.
 */
export function DocumentAiSettingsPage() {
  const me = useMe();
  const isAdmin = me.data?.system_role === "admin";
  const settings = useInstallationDocumentAi({ enabled: isAdmin });
  const update = useSetInstallationDocumentAi();
  // Held here, not in the form, which remounts with every saved version.
  const reindexAll = useReindexEverywhere();
  const [reindex, setReindex] = useState(false);

  let content;
  if (!isAdmin) {
    content = (
      <p className="text-muted-foreground">
        Only admins can change these settings.
      </p>
    );
  } else if (settings.isPending) {
    content = <Loading />;
  } else if (settings.isError) {
    content = (
      <ErrorText>
        Could not load the settings: {settings.error.message}
      </ErrorText>
    );
  } else {
    // Keyed by the version, so the form shows the saved values again after every save.
    content = (
      <SettingsForm
        key={settings.data.version}
        settings={settings.data}
        update={update}
        reindexAll={reindexAll}
        reindex={reindex}
        setReindex={setReindex}
      />
    );
  }
  return (
    <section className="flex max-w-238 flex-col gap-6">
      <SettingsPageHeading
        title="Document AI"
        description="How documents are chunked, indexed and searched, for every Workspace."
      />
      {content}
    </section>
  );
}

function SettingsForm({
  settings,
  update,
  reindexAll,
  reindex,
  setReindex,
}: {
  settings: InstallationDocumentAi;
  update: ReturnType<typeof useSetInstallationDocumentAi>;
  reindexAll: ReturnType<typeof useReindexEverywhere>;
  reindex: boolean;
  setReindex: (on: boolean) => void;
}) {
  const [values, setValues] = useState<Record<string, SettingValue>>(
    settings.values,
  );
  const [bounds, setBounds] = useState<BoundsDraft>(settings.bounds);

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    reindexAll.reset();
    const before = settings.values;
    update.mutate(
      {
        version: settings.version,
        values,
        bounds: Object.fromEntries(
          Object.entries(bounds).map(([key, b]) => [
            key,
            { min: b.min as number, max: b.max as number },
          ]),
        ),
      },
      {
        onSuccess: (saved) => {
          toast.success("Document AI settings saved.");
          setReindex(
            saved.knobs.some(
              (k) => k.reindex && saved.values[k.key] !== before[k.key],
            ),
          );
        },
      },
    );
  }

  return (
    <form
      onSubmit={onSubmit}
      aria-label="Document AI settings"
      className="flex flex-col gap-6"
    >
      <Tabs defaultValue={KNOB_GROUPS[0]?.key} className="gap-6">
        <TabsList
          aria-label="Document AI setting groups"
          className="gap-5 px-0"
        >
          {KNOB_GROUPS.map((group) => (
            <TabsTrigger key={group.key} value={group.key}>
              {group.title}
            </TabsTrigger>
          ))}
        </TabsList>
        <SettingsCard
          footer={
            <>
              <p className="flex-1 text-sm text-subtle-foreground">
                Saves all four tabs together.
              </p>
              <Button type="submit" variant="primary" disabled={update.isPending}>
                Save settings
              </Button>
            </>
          }
        >
          {KNOB_GROUPS.map((group) => (
            <TabsContent key={group.key} value={group.key}>
              <section aria-label={group.title} className="divide-y divide-border">
                {settings.knobs
                  .filter((knob) => knob.group === group.key)
                  .map((knob) => (
                    <KnobRow
                      key={knob.key}
                      knob={knob}
                      value={values[knob.key] ?? knob.default}
                      onChange={(v) => setValues({ ...values, [knob.key]: v })}
                      bounds={bounds[knob.key]}
                      onBounds={(b) => setBounds({ ...bounds, [knob.key]: b })}
                    />
                  ))}
              </section>
            </TabsContent>
          ))}
        </SettingsCard>
      </Tabs>
      {update.isError && <ErrorText>{update.error.message}</ErrorText>}
      {reindex && (
        <div className="flex flex-col gap-2 rounded-pill border border-border bg-surface px-4 py-3">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <div className="flex min-w-0 flex-[1_1_360px] items-center gap-3">
              <Info aria-hidden="true" className="size-4 shrink-0 text-info-strong" />
              <p role="status" className="text-muted-foreground">
                Saved. The new settings apply to documents indexed from now on.
                Re-index every Workspace&apos;s documents to apply them to the others?
              </p>
            </div>
            <Button
              type="button"
              variant="secondary"
              disabled={reindexAll.isPending}
              onClick={() =>
                reindexAll.mutate(undefined, {
                  onSuccess: () => {
                    toast.success("Re-indexing every Workspace's documents.");
                    setReindex(false);
                  },
                })
              }
            >
              Re-index now
            </Button>
            <Button type="button" variant="ghost" onClick={() => setReindex(false)}>
              Not now
            </Button>
          </div>
          {reindexAll.isError && <ErrorText>{reindexAll.error.message}</ErrorText>}
        </div>
      )}
    </form>
  );
}

function KnobRow({
  knob,
  value,
  onChange,
  bounds,
  onBounds,
}: {
  knob: KnobInfo;
  value: SettingValue;
  onChange: (value: SettingValue) => void;
  bounds?: { min: SettingValue; max: SettingValue };
  onBounds: (bounds: { min: SettingValue; max: SettingValue }) => void;
}) {
  const id = useId();
  const descriptionId = `${id}-description`;

  return (
    <div className="flex flex-wrap items-start justify-between gap-4 px-5 py-4">
      <div className="min-w-0 flex-[1_1_320px]">
        <label htmlFor={id} className="font-medium">{knob.label}</label>
        <p id={descriptionId} className="mt-0.5 text-muted-foreground">{knob.description}</p>
        <div className="mt-2.5 flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
          <Badge variant={knob.owner ? "success" : "neutral"}>
            {knob.owner ? "Owners may override" : "Admin only"}
          </Badge>
          {bounds && (
            <>
              <span>between</span>
              <Input
                aria-label={`${knob.label}: owners' minimum`}
                type="number"
                step={knob.kind === "int" ? 1 : "any"}
                value={String(bounds.min)}
                onChange={(e) =>
                  onBounds({ ...bounds, min: parseNumber(e.target.value) })
                }
                className="h-7 w-20 tabular-nums"
              />
              <span>and</span>
              <Input
                aria-label={`${knob.label}: owners' maximum`}
                type="number"
                step={knob.kind === "int" ? 1 : "any"}
                value={String(bounds.max)}
                onChange={(e) =>
                  onBounds({ ...bounds, max: parseNumber(e.target.value) })
                }
                className="h-7 w-20 tabular-nums"
              />
            </>
          )}
        </div>
      </div>
      <KnobControl
        id={id}
        descriptionId={descriptionId}
        knob={knob}
        value={value}
        onChange={onChange}
      />
    </div>
  );
}
