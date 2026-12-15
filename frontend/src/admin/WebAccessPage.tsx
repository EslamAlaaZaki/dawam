"use client";

import { Pencil, Shield, Trash2 } from "lucide-react";
import { useState, type FormEvent } from "react";

import {
  useDeleteWebProvider,
  useSaveWebProvider,
  useSaveWebSettings,
  useTestWebProvider,
  useWebSettings,
  type WebProvider,
  type WebProviderKind,
  type WebSettings,
} from "../api/web";
import { ConfirmDialog } from "../components/entity/ConfirmDialog";
import { EntityRowMenu } from "../components/entity/EntityTable";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { toast } from "../components/ui/sonner";
import { Switch } from "../components/ui/switch";
import { relativeTime } from "../lib/relativeTime";
import { Loading } from "../shell/Loading";
import { FieldSelect } from "../components/ui/field-select";
import { AdminFormDialog, ErrorText, h3Classes, labelClasses } from "./parts";
import { SettingsCard, SettingsPageHeading } from "./SettingsSection";

const LABELS: Record<WebProviderKind, string> = {
  searxng: "SearXNG",
  langsearch: "LangSearch",
};

/**
 * Web search and web fetch for the assistant (ADR 0008): one switch, off by default; the
 * search providers (SearXNG, internal; LangSearch, external), each tested here; and the
 * provider of normal and of internal-only Workspaces. Admins only.
 */
export function WebAccessPage() {
  const settings = useWebSettings();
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
      <WebSwitchForm key={saved.updated_at ?? "none"} saved={saved} />
      <section aria-labelledby="search-providers" className="mt-4 flex flex-col gap-4">
        <div>
          <h2 id="search-providers" className={h3Classes}>Search providers</h2>
          <p className="text-sm text-muted-foreground">Set one up, test it, then pick it above.</p>
        </div>
        <div className="divide-y divide-border rounded-pill border border-border bg-surface-raised">
          <ProviderRow kind="searxng" provider={saved.providers.find((provider) => provider.kind === "searxng")} />
          <ProviderRow kind="langsearch" provider={saved.providers.find((provider) => provider.kind === "langsearch")} />
        </div>
      </section>
    </section>
  );
}

function WebSwitchForm({ saved }: { saved: WebSettings }) {
  const save = useSaveWebSettings();
  const [enabled, setEnabled] = useState(saved.enabled);
  const internal = saved.providers.filter((p) => p.internal);

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const pick = (name: string) =>
      (String(form.get(name) ?? "") || null) as WebProviderKind | null;
    save.mutate(
      {
        enabled,
        normal_provider: pick("normal_provider"),
        internal_provider: pick("internal_provider"),
      },
      { onSuccess: () => toast.success("Web access saved.") },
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
          <div className="flex items-center gap-6 px-5 py-4">
            <div className="flex-1">
              <label htmlFor="web-normal-provider" className="font-medium">Search for Workspaces</label>
              <p id="web-normal-description" className="mt-0.5 text-sm text-muted-foreground">Used by every Workspace that is not internal-only.</p>
            </div>
            <FieldSelect
              id="web-normal-provider"
              aria-describedby="web-normal-description"
              name="normal_provider"
              className="h-8 w-65"
              defaultValue={saved.normal_provider ?? ""}
              options={[
                { value: "", label: "None: no web search" },
                ...saved.providers.map((provider) => ({
                  value: provider.kind,
                  label: `${provider.label} (${provider.internal ? "internal" : "external"})`,
                })),
              ]}
            />
          </div>
          <div className="flex items-center gap-6 px-5 py-4">
            <div className="flex-1">
              <label htmlFor="web-internal-provider" className="font-medium">Search for internal-only Workspaces</label>
              <p id="web-internal-description" className="mt-0.5 text-sm text-muted-foreground">Only internal providers can be picked.</p>
            </div>
            <FieldSelect
              id="web-internal-provider"
              aria-describedby="web-internal-description"
              name="internal_provider"
              className="h-8 w-65"
              defaultValue={saved.internal_provider ?? ""}
              options={[
                { value: "", label: "None: no web access" },
                ...internal.map((provider) => ({ value: provider.kind, label: `${provider.label} (internal)` })),
              ]}
            />
          </div>
        </div>
        {save.isError && <div className="px-5 pb-4"><ErrorText>{save.error.message}</ErrorText></div>}
      </SettingsCard>
    </form>
  );
}

function ProviderRow({ kind, provider }: { kind: WebProviderKind; provider: WebProvider | undefined }) {
  const test = useTestWebProvider();
  const remove = useDeleteWebProvider();
  const [editing, setEditing] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [testedVersion, setTestedVersion] = useState<string>();
  const label = provider?.label ?? LABELS[kind];
  const internal = provider?.internal ?? kind === "searxng";
  const testOk = provider?.test_ok;
  const headingId = kind + "-provider";
  const error = provider && (
    (testedVersion === provider.updated_at ? test.error?.message : undefined) ?? provider.test_error
  );

  return (
    <section aria-labelledby={headingId} className="flex items-start gap-4 px-5 py-4">
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <h3 id={headingId} className="font-medium">{label}</h3>
          <Badge variant="outline" className="bg-surface ring-border">{internal ? "Internal" : "External"}</Badge>
        </div>
        {provider ? (
          kind === "searxng" ? (
            <p className="mt-1 truncate font-mono text-sm text-muted-foreground" title={provider.base_url ?? undefined}>{provider.base_url}</p>
          ) : (
            <p className="mt-1 text-sm text-muted-foreground">{provider.has_api_key ? "API key saved" : "No API key saved"}</p>
          )
        ) : (
          <p className="mt-1 text-sm text-muted-foreground">Not set up</p>
        )}
        {error && <div className="mt-1.5"><ErrorText>{error}</ErrorText></div>}
      </div>
      {provider ? (
        <>
          <div className="text-right">
            <Badge variant={testOk == null ? "neutral" : testOk ? "success" : "danger"} dot={testOk != null}>
              {testOk == null ? "Not tested" : testOk ? "Test passed" : "Test failed"}
            </Badge>
            {provider.last_tested_at && (
              <time dateTime={provider.last_tested_at} className="mt-1 block text-xs text-subtle-foreground">
                {relativeTime(provider.last_tested_at)}
              </time>
            )}
          </div>
          <Button
            type="button"
            disabled={test.isPending}
            onClick={() => {
              setTestedVersion(provider.updated_at);
              test.mutate(kind, {
                onSuccess: (tested) => tested.test_ok
                  ? toast.success(label + " answered.")
                  : toast.error(label + " did not answer."),
              });
            }}
          >
            Test
          </Button>
          <EntityRowMenu name={label} items={[
            { label: kind === "searxng" ? "Edit" : "Change key", icon: Pencil, opensDialog: true, onSelect: () => setEditing(true) },
            { label: "Remove", icon: Trash2, danger: true, opensDialog: true, onSelect: () => setRemoving(true) },
          ]} />
        </>
      ) : (
        <Button type="button" onClick={() => setEditing(true)}>Set up</Button>
      )}
      {editing && (
        <ProviderDialog
          kind={kind}
          provider={provider}
          onClose={() => setEditing(false)}
          onSaved={() => {
            test.reset();
            setEditing(false);
          }}
        />
      )}
      <ConfirmDialog
        open={removing}
        onOpenChange={(open) => {
          if (!open) remove.reset();
          setRemoving(open);
        }}
        title={"Remove " + label + "?"}
        description="Workspaces that search through it have no web search until another provider is chosen."
        confirmLabel="Remove"
        pending={remove.isPending}
        error={remove.error}
        onConfirm={() => remove.mutate(kind, {
          onSuccess: () => {
            test.reset();
            setRemoving(false);
          },
        })}
      />
    </section>
  );
}

function ProviderDialog({
  kind,
  provider,
  onClose,
  onSaved,
}: {
  kind: WebProviderKind;
  provider: WebProvider | undefined;
  onClose: () => void;
  onSaved: () => void;
}) {
  const save = useSaveWebProvider();
  const label = LABELS[kind];
  const searxng = kind === "searxng";
  const title = provider ? (searxng ? "Edit SearXNG" : "Change LangSearch key") : "Set up " + label;

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const apiKey = String(form.get("api_key") ?? "").trim();
    const body = searxng
      ? { base_url: String(form.get("base_url") ?? "").trim() }
      : apiKey ? { api_key: apiKey } : {};
    save.mutate({ kind, body }, {
      onSuccess: () => {
        toast.success(label + " saved.");
        onSaved();
      },
    });
  }

  return (
    <AdminFormDialog
      title={title}
      description={searxng ? (
        <>
          Your self-hosted SearXNG server, no API key. Turn on its JSON output: add{" "}
          <code className="font-mono text-xs">json</code> under{" "}
          <code className="font-mono text-xs">search.formats</code> in its settings.yml.
        </>
      ) : (
        "A cloud search API with a free tier. Queries go to LangSearch under this installation's key; internal-only Workspaces never use it."
      )}
      pending={save.isPending}
      error={save.error}
      onClose={onClose}
      onSubmit={onSubmit}
    >
      {searxng ? (
        <label className={labelClasses}>
          SearXNG URL
          <Input name="base_url" className="h-8 font-mono" placeholder="http://searxng:8080" defaultValue={provider?.base_url ?? ""} required />
        </label>
      ) : (
        <label className={labelClasses}>
          API key
          <Input
            name="api_key"
            type="password"
            className="h-8"
            autoComplete="new-password"
            placeholder={provider?.has_api_key ? "Saved: leave empty to keep it" : ""}
            required={!provider?.has_api_key}
          />
        </label>
      )}
    </AdminFormDialog>
  );
}
