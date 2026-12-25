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
import { Tabs, TabsList, TabsTrigger, TabsContent } from "../components/ui/tabs";
import { Switch } from "../components/ui/switch";
import { relativeTime } from "../lib/relativeTime";
import { Loading } from "../shell/Loading";
import { ErrorText, h3Classes } from "./parts";
import { SettingsCard, SettingsPageHeading } from "./SettingsSection";
import { ProviderDialog } from "./WebProviderDialog";

/** One switch gates search and fetch. Each Workspace group has its own search and reading orders.
 * Providers are registered and tested independently of saving those orders (ADR 0008).
 */
export function WebAccessPage() {
  const settings = useWebSettings();
  const toggle = useSaveWebSettings();
  const [active,setActive] = useState("search");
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
      <SettingsCard>
        <div className="flex items-center gap-6 px-5 py-4">
          <div className="flex-1">
            <label htmlFor="web-enabled" className="font-medium">Let the assistant use the web</label>
            <p id="web-enabled-description" className="mt-0.5 text-sm text-muted-foreground">Off: the assistant has no web access at all.</p>
          </div>
          <Switch id="web-enabled" aria-describedby="web-enabled-description"
            checked={toggle.isPending ? toggle.variables.enabled === true : saved.enabled}
            disabled={toggle.isPending}
            onCheckedChange={enabled => toggle.mutate({enabled}, {
              onSuccess: () => toast.success(enabled ? "Web access is on." : "Web access is off."),
            })} />
        </div>
        {toggle.isError && <div className="px-5 pb-4"><ErrorText>{toggle.error.message}</ErrorText></div>}
      </SettingsCard>
      <Tabs value={active} onValueChange={setActive} className="gap-4">
        <TabsList aria-label="Web access" className="mt-1 gap-1 px-0">
          <TabsTrigger value="search" className="h-9 px-3 py-0">Search</TabsTrigger>
          <TabsTrigger value="reading" className="h-9 px-3 py-0">Page reading</TabsTrigger>
        </TabsList>
        {/* Both forms stay mounted so changing tabs preserves each draft. */}
        {["search","reading"].map(tab => (
          <TabsContent key={tab} value={tab} forceMount hidden={active !== tab}>
            <WebTab saved={saved} reading={tab === "reading"} />
          </TabsContent>
        ))}
      </Tabs>
    </section>
  );
}

type TabProps = {saved:WebSettings; reading:boolean};

function WebTab({saved,reading}:TabProps) {
  const [dialog,setDialog] = useState<string | null>(null);
  const providers = reading ? saved.readers : saved.providers;
  const heading = reading ? "page-readers" : "search-providers";
  return (
    <>
      <OrderForm saved={saved} reading={reading} />
      <section aria-labelledby={heading} className="mt-8 flex flex-col gap-4">
        <div className="flex items-end justify-between gap-4">
          <div>
            <h2 id={heading} className={h3Classes}>{reading ? "Page readers" : "Search providers"}</h2>
            <p className="text-sm text-muted-foreground">Add one, test it, then put it in the order above.</p>
          </div>
          <Button onClick={() => setDialog("pick")}><Plus />{reading ? "Add reader" : "Add provider"}</Button>
        </div>
        <div className="divide-y divide-border rounded-pill border border-border bg-surface-raised">
          {providers.map(p => (
            <ProviderRow reading={reading} key={p.kind + p.updated_at} provider={p} onEdit={() => setDialog(p.kind)} />
          ))}
          {!reading && !providers.length && <p className="px-5 py-4 text-sm text-muted-foreground">No search providers yet.</p>}
        </div>
        {dialog && <ProviderDialog reading={reading} initial={dialog} saved={saved} onClose={() => setDialog(null)} />}
      </section>
    </>
  );
}

function OrderForm({saved,reading}:TabProps) {
  const save = useSaveWebSettings();
  const providers = reading ? saved.readers : saved.providers;
  const [normalDraft, setNormal] = useState<string[]>();
  const [internalDraft, setInternal] = useState<string[]>();
  // A provider can be removed or made external while an order has unsaved edits.
  const normal = (normalDraft ?? (reading ? saved.normal_readers : saved.normal_provider ? [saved.normal_provider, ...saved.normal_backups] : []))
    .filter(kind => providers.some(p => p.kind === kind));
  const internal = (internalDraft ?? (reading ? saved.internal_readers : saved.internal_provider ? [saved.internal_provider, ...saved.internal_backups] : []))
    .filter(kind => providers.some(p => p.kind === kind && p.internal));

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    save.mutate(
      reading ? {normal_readers: normal, internal_readers: internal} : {
        normal_provider: normal[0] ?? null,
        internal_provider: internal[0] ?? null,
        normal_backups: normal.slice(1),
        internal_backups: internal.slice(1),
      },
      { onSuccess: () => {
        setNormal(undefined);
        setInternal(undefined);
        toast.success("Web access saved.");
      } },
    );
  }

  return (
    <form onSubmit={onSubmit} aria-label={reading ? "Page reading" : "Web access"}>
      <SettingsCard
        footer={
          <>
            <p className="flex flex-1 items-start gap-2 text-sm text-muted-foreground">
              <Shield className="mt-0.5 size-4 shrink-0 text-subtle-foreground" aria-hidden />
              <span>{reading
                ? "DAWAM checks every link first and never opens internal company addresses. A link with a “?” in it is never sent to an external reader, because it can carry private data."
                : "Sensitive data (names, numbers, emails, dates) is removed before a search goes out."}</span>
            </p>
            <Button type="submit" variant="primary" className="ms-2" disabled={save.isPending}>Save</Button>
          </>
        }
      >
        <div className="divide-y divide-border">
          <OrderList reading={reading} providers={providers} order={normal} setOrder={setNormal} />
          <OrderList reading={reading} internal providers={providers} order={internal} setOrder={setInternal} />
        </div>
        {save.isError && <div className="px-5 pb-4"><ErrorText>{save.error.message}</ErrorText></div>}
      </SettingsCard>
    </form>
  );
}

function OrderList({reading,internal, providers, order, setOrder}: {
  reading: boolean;
  internal?: boolean;
  providers: WebProvider[];
  order: string[];
  setOrder: (order: string[]) => void;
}) {
  const free = providers.filter(p => !order.includes(p.kind) && (!internal || p.internal));
  const pick = order.length ? "Add a backup" : reading ? "Pick a reader" : "Pick a provider";
  const title = (reading ? "Reading" : "Search") + (internal ? " for internal-only Workspaces" : " for Workspaces");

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
          {reading
            ? internal ? "Only internal readers can be picked." : "Used by every Workspace that is not internal-only. If a reader fails, finds too little text or cannot read a PDF, the next one is tried."
            : internal ? "Only internal providers can be picked." : "Used by every Workspace that is not internal-only. If the first provider fails, the next one is tried."}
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
            {reading ? "None: no page reading" : internal ? "None: no web access" : "None: no web search"}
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

function ProviderRow({reading,provider, onEdit}: {reading:boolean;provider: WebProvider; onEdit: () => void}) {
  const test = useTestWebProvider(reading);
  const remove = useDeleteWebProvider(reading);
  const [removing, setRemoving] = useState(false);
  const {kind, label, internal, test_ok: testOk} = provider;
  const custom = kind.startsWith("custom-");
  const editable = custom || kind === "searxng" || kind === "crawl4ai";
  const headingId = kind + (reading ? "-reader" : "-provider");
  const error = test.error?.message ?? provider.test_error;

  return (
    <section aria-labelledby={headingId} className="flex items-start gap-4 px-5 py-4">
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <h3 id={headingId} className="truncate font-medium" title={label}>{label}</h3>
          <Badge variant="outline" className="bg-surface ring-border">{internal ? "Internal" : "External"}</Badge>
          {custom && <Badge variant="outline" className="bg-surface ring-border">Custom</Badge>}
        </div>
        {kind === "builtin" ? (
          <p className="mt-1 text-sm text-muted-foreground">DAWAM opens the page itself. No key needed. No PDF.</p>
        ) : editable ? (
          <p className="mt-1 truncate font-mono text-sm text-muted-foreground" title={provider.base_url}>{provider.base_url}</p>
        ) : (
          <p className="mt-1 text-sm text-muted-foreground">{provider.has_api_key ? "API key saved" : kind === "jina" ? "No key: 20 pages a minute" : "No API key saved"}</p>
        )}
        {"url_from_env" in provider && (provider.url_from_env || provider.key_from_env) && (
          <p className="mt-1 text-xs text-muted-foreground">
            {provider.url_from_env ? (provider.key_from_env ? "URL and API key" : "URL") : "API key"} from .env
          </p>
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
        onSuccess: tested => ("test_ok" in tested ? tested.test_ok : !tested.error) ? toast.success(label + " answered.") : toast.error(label + " did not answer."),
      })}>{test.isPending ? "Testing…" : "Test"}</Button>
      {kind === "builtin" ? <span className="w-8" /> : <EntityRowMenu name={label} items={[
        { label: editable ? "Edit" : provider.has_api_key ? "Change key" : "Add key", icon: Pencil, opensDialog: true, onSelect: onEdit },
        { label: "Remove", icon: Trash2, danger: true, opensDialog: true, onSelect: () => setRemoving(true) },
      ]} />}
      <ConfirmDialog
        open={removing}
        onOpenChange={(open) => {
          if (!open) remove.reset();
          setRemoving(open);
        }}
        title={"Remove " + label + "?"}
        description={reading ? "It is also taken out of the reading order above. Workspaces with no reader left cannot open pages." : "It is also taken out of the search order above. Workspaces with no provider left have no web search."}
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
