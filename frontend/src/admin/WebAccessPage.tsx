"use client";

import { ArrowDown, ArrowUp, Pencil, Plus, Shield, Trash2, TriangleAlert, X } from "lucide-react";
import { useState, type FormEvent } from "react";

import {
  useDeleteWebProvider,
  useSaveWebSettings,
  useTestWebProvider,
  useWebSettings,
  type WebProvider,
  type WebSettings,
} from "../api/web";
import { ConfirmDialog } from "../components/entity/ConfirmDialog";
import { EntityRowMenu } from "../components/entity/EntityTable";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { FieldSelect } from "../components/ui/field-select";
import { toast } from "../components/ui/sonner";
import { Switch } from "../components/ui/switch";
import { relativeTime } from "../lib/relativeTime";
import { Loading } from "../shell/Loading";
import { ErrorText, h3Classes } from "./parts";
import { SettingsCard, SettingsPageHeading } from "./SettingsSection";
import { ProviderDialog } from "./WebProviderDialog";

/** One switch gates search and fetch. Each Workspace group has its own search order.
 * Providers are registered and tested independently of saving those orders (ADR 0008).
 */
export function WebAccessPage() {
  const settings = useWebSettings();
  const [dialog, setDialog] = useState<string | null>(null);
  if (settings.isPending) {
    return <Loading />;
  }
  if (settings.isError) {
    return (
      <ErrorText>
        Could not load the web access settings: {settings.error.message}
      </ErrorText>
    );
  }
  const saved = settings.data;
  return (
    <section className="flex max-w-220 flex-col gap-4">
      <SettingsPageHeading
        title="Web access"
        enabled={saved.enabled}
        description={
          saved.enabled
            ? "The assistant may search the web and read pages members link to. Every query is audited and shown in the chat."
            : "Off: the assistant has no web access."
        }
      />
      <WebSwitchForm saved={saved} />
      <section aria-labelledby="search-providers" className="mt-4 flex flex-col gap-4">
        <div className="flex items-end justify-between gap-4">
          <div>
            <h2 id="search-providers" className={h3Classes}>Search providers</h2>
            <p className="text-sm text-muted-foreground">Add one, test it, then put it in the order above.</p>
          </div>
          <Button onClick={() => setDialog("pick")}><Plus />Add provider</Button>
        </div>
        <div className="divide-y divide-border rounded-pill border border-border bg-surface-raised">
          {saved.providers.map(p => (
            <ProviderRow key={p.kind + p.updated_at} provider={p} onEdit={() => setDialog(p.kind)} />
          ))}
          {!saved.providers.length && <p className="px-5 py-4 text-sm text-muted-foreground">No search providers yet.</p>}
        </div>
        {dialog && <ProviderDialog initial={dialog} saved={saved} onClose={() => setDialog(null)} />}
      </section>
    </section>
  );
}

function WebSwitchForm({ saved }: { saved: WebSettings }) {
  const save = useSaveWebSettings();
  const [switchDraft, setEnabled] = useState<boolean>();
  const [normalDraft, setNormal] = useState<string[]>();
  const [internalDraft, setInternal] = useState<string[]>();
  // A provider can be removed or made external while an order has unsaved edits.
  const enabled = switchDraft ?? saved.enabled;
  const normal = (normalDraft ?? (saved.normal_provider ? [saved.normal_provider, ...saved.normal_backups] : []))
    .filter(kind => saved.providers.some(p => p.kind === kind));
  const internal = (internalDraft ?? (saved.internal_provider ? [saved.internal_provider, ...saved.internal_backups] : []))
    .filter(kind => saved.providers.some(p => p.kind === kind && p.internal));

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    save.mutate(
      {
        enabled,
        normal_provider: normal[0] ?? null,
        internal_provider: internal[0] ?? null,
        normal_backups: normal.slice(1),
        internal_backups: internal.slice(1),
      },
      { onSuccess: () => {
        setEnabled(undefined);
        setNormal(undefined);
        setInternal(undefined);
        toast.success("Web access saved.");
      } },
    );
  }

  return (
    <form onSubmit={onSubmit} aria-label="Web access">
      <SettingsCard
        footer={
          <>
            <p className="flex flex-1 items-start gap-2 text-sm text-muted-foreground">
              <Shield className="mt-0.5 size-4 shrink-0 text-subtle-foreground" aria-hidden />
              <span>Sensitive data (names, numbers, emails, dates) is removed before a search goes out. DAWAM opens pages itself and never opens internal company addresses.</span>
            </p>
            <Button type="submit" variant="primary" className="ms-2" disabled={save.isPending}>Save</Button>
          </>
        }
      >
        <div className="divide-y divide-border">
          <div className="flex items-center gap-6 px-5 py-4">
            <div className="flex-1">
              <label htmlFor="web-enabled" className="font-medium">Let the assistant use the web</label>
              <p id="web-enabled-description" className="mt-0.5 text-sm text-muted-foreground">Off: the assistant has no web access at all.</p>
            </div>
            <Switch id="web-enabled" aria-describedby="web-enabled-description" checked={enabled} onCheckedChange={setEnabled} />
          </div>
          <SearchOrder providers={saved.providers} order={normal} setOrder={setNormal} />
          <SearchOrder internal providers={saved.providers} order={internal} setOrder={setInternal} />
        </div>
        {save.isError && <div className="px-5 pb-4"><ErrorText>{save.error.message}</ErrorText></div>}
      </SettingsCard>
    </form>
  );
}

function SearchOrder({internal, providers, order, setOrder}: {
  internal?: boolean;
  providers: WebProvider[];
  order: string[];
  setOrder: (order: string[]) => void;
}) {
  const free = providers.filter(p => !order.includes(p.kind) && (!internal || p.internal));
  const pick = order.length ? "Add a backup" : "Pick a provider";
  const title = internal ? "Search for internal-only Workspaces" : "Search for Workspaces";

  function move(index: number, delta: number) {
    const next = [...order];
    const item = next[index];
    if (item === undefined) return;
    next.splice(index, 1);
    next.splice(index + delta, 0, item);
    setOrder(next);
  }

  return (
    <section aria-label={title} className="flex items-start gap-6 px-5 py-4">
      <div className="flex-1">
        <h3 className="font-medium">{title}</h3>
        <p className="mt-0.5 text-sm text-muted-foreground">
          {internal ? "Only internal providers can be picked." : "Used by every Workspace that is not internal-only. If the first provider fails, the next one is tried."}
        </p>
      </div>
      <div className="flex w-85 shrink-0 flex-col gap-2">
        {order.length ? (
          <ol className="divide-y divide-border rounded-md border border-border">
            {order.map((kind, i) => {
              const provider = providers.find(p => p.kind === kind);
              if (!provider) return null;
              const {label} = provider;
              return (
                <li key={kind} className="flex h-10 items-center gap-2 ps-2.5 pe-1.5">
                  <span className="w-13 shrink-0 text-xs text-subtle-foreground">
                    {!i ? "First" : order.length > 2 ? "Backup " + i : "Backup"}
                  </span>
                  <span className="flex-1 truncate" title={label}>{label}</span>
                  <Badge variant="outline" className="bg-surface ring-border">{provider.internal ? "Internal" : "External"}</Badge>
                  <div className="flex">
                    <Button type="button" variant="ghost" size="icon" className="h-7 w-6" disabled={!i}
                      aria-label={`Move ${label} up`} onClick={() => move(i, -1)}><ArrowUp /></Button>
                    <Button type="button" variant="ghost" size="icon" className="h-7 w-6" disabled={i === order.length - 1}
                      aria-label={`Move ${label} down`} onClick={() => move(i, 1)}><ArrowDown /></Button>
                    <Button type="button" variant="ghost" size="icon" className="h-7 w-6"
                      aria-label={`Take ${label} out`} onClick={() => setOrder(order.filter(k => k !== kind))}><X /></Button>
                  </div>
                </li>
              );
            })}
          </ol>
        ) : (
          <p className="rounded-md border border-dashed border-border-strong p-2.5 text-sm text-muted-foreground">
            {internal ? "None: no web access" : "None: no web search"}
          </p>
        )}
        {free.length > 0 && (
          <FieldSelect aria-label={pick} placeholder={pick} value="" className="h-8 w-full"
            onValueChange={kind => { if (kind) setOrder([...order, kind]); }}
            options={free.map(p => ({value:p.kind, label:`${p.label} (${p.internal ? "internal" : "external"})`}))} />
        )}
      </div>
    </section>
  );
}

function ProviderRow({provider, onEdit}: {provider: WebProvider; onEdit: () => void}) {
  const test = useTestWebProvider();
  const remove = useDeleteWebProvider();
  const [removing, setRemoving] = useState(false);
  const {kind, label, internal, test_ok: testOk} = provider;
  const custom = kind.startsWith("custom-");
  const editable = custom || kind === "searxng";
  const headingId = kind + "-provider";
  const error = test.error?.message ?? provider.test_error;

  return (
    <section aria-labelledby={headingId} className="flex items-start gap-4 px-5 py-4">
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <h3 id={headingId} className="truncate font-medium" title={label}>{label}</h3>
          <Badge variant="outline" className="bg-surface ring-border">{internal ? "Internal" : "External"}</Badge>
          {custom && <Badge variant="outline" className="bg-surface ring-border">Custom</Badge>}
        </div>
        {editable ? (
          <p className="mt-1 truncate font-mono text-sm text-muted-foreground" title={provider.base_url}>{provider.base_url}</p>
        ) : (
          <p className="mt-1 text-sm text-muted-foreground">{provider.has_api_key ? "API key saved" : "No API key saved"}</p>
        )}
        {provider.test_warning && <p className="mt-1.5 flex gap-1.5 text-sm text-warning-strong">
          <TriangleAlert className="mt-0.5 size-3.5 shrink-0" aria-hidden />{provider.test_warning}
        </p>}
        {error && <div className="mt-1.5 wrap-anywhere"><ErrorText>{error}</ErrorText></div>}
      </div>
      <div className="text-end">
        <Badge variant={testOk == null ? "neutral" : testOk ? "success" : "danger"} dot={testOk != null}>
          {testOk == null ? "Not tested" : testOk ? "Test passed" : "Test failed"}
        </Badge>
        {provider.last_tested_at && (
          <time dateTime={provider.last_tested_at} className="mt-1 block text-xs text-subtle-foreground">
            {relativeTime(provider.last_tested_at)}
          </time>
        )}
      </div>
      <Button type="button" disabled={test.isPending} onClick={() => test.mutate(kind, {
        onSuccess: tested => tested.test_ok ? toast.success(label + " answered.") : toast.error(label + " did not answer."),
      })}>{test.isPending ? "Testing…" : "Test"}</Button>
      <EntityRowMenu name={label} items={[
        { label: editable ? "Edit" : "Change key", icon: Pencil, opensDialog: true, onSelect: onEdit },
        { label: "Remove", icon: Trash2, danger: true, opensDialog: true, onSelect: () => setRemoving(true) },
      ]} />
      <ConfirmDialog
        open={removing}
        onOpenChange={(open) => {
          if (!open) remove.reset();
          setRemoving(open);
        }}
        title={"Remove " + label + "?"}
        description="It is also taken out of the search order above. Workspaces with no provider left have no web search."
        confirmLabel="Remove"
        pending={remove.isPending}
        error={remove.error}
        onConfirm={() => remove.mutate(kind, {
          onSuccess: () => {
            toast.success(label + " removed.");
            setRemoving(false);
          },
        })}
      />
    </section>
  );
}
