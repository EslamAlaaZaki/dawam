"use client";

import { useState, type FormEvent, type ReactNode } from "react";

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
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { toast } from "../components/ui/sonner";
import { Switch } from "../components/ui/switch";
import { Loading } from "../shell/Loading";
import { ErrorText, NativeSelect, labelClasses } from "./parts";
import { SettingsCard, SettingsPageHeading, SettingsSection } from "./SettingsSection";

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
  const byKind = (kind: WebProviderKind) =>
    saved.providers.find((p) => p.kind === kind);
  return (
    <section className="flex max-w-238 flex-col gap-6">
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
      <SettingsSection
        title="Search providers"
        description="Where web searches are sent. Register one, test it, then pick it above."
      >
        <div className="flex flex-col gap-3">
          <SearxngForm
            key={`searxng-${byKind("searxng")?.updated_at ?? "none"}`}
            provider={byKind("searxng")}
          />
          <LangSearchForm
            key={`langsearch-${byKind("langsearch")?.updated_at ?? "none"}`}
            provider={byKind("langsearch")}
          />
        </div>
      </SettingsSection>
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
    <SettingsSection
      title="Web search and fetch"
      description="Before a search goes out, DAWAM removes sensitive data from it (names, numbers, emails, dates and the like), so only the topic is sent. DAWAM opens web pages itself and never opens internal company addresses."
      onSubmit={onSubmit}
      formLabel="Web access"
    >
      <SettingsCard
        footer={
          <Button type="submit" variant="primary" className="ms-auto" disabled={save.isPending}>
            Save
          </Button>
        }
      >
        <div className="flex flex-col gap-4 p-5">
          <label className="flex items-center justify-between gap-3 font-medium">
            Let the assistant use the web
            <Switch checked={enabled} onCheckedChange={setEnabled} />
          </label>
          <label className={labelClasses}>
            Search provider for Workspaces
            <NativeSelect
              name="normal_provider"
              className="h-8"
              defaultValue={saved.normal_provider ?? ""}
            >
              <option value="">None: no web search</option>
              {saved.providers.map((p) => (
                <option key={p.kind} value={p.kind}>
                  {p.label} ({p.internal ? "internal" : "external"})
                </option>
              ))}
            </NativeSelect>
          </label>
          <label className={labelClasses}>
            Search provider for internal-only Workspaces
            <NativeSelect
              name="internal_provider"
              className="h-8"
              defaultValue={saved.internal_provider ?? ""}
            >
              <option value="">None: no web access</option>
              {internal.map((p) => (
                <option key={p.kind} value={p.kind}>
                  {p.label} (internal)
                </option>
              ))}
            </NativeSelect>
          </label>
          {save.isError && <ErrorText>{save.error.message}</ErrorText>}
        </div>
      </SettingsCard>
    </SettingsSection>
  );
}

function TestStatus({ provider }: { provider: WebProvider }) {
  const { test_ok } = provider;
  if (test_ok === null) {
    return <Badge className="ms-auto" variant="neutral">Not tested</Badge>;
  }
  return (
    <Badge className="ms-auto" variant={test_ok ? "success" : "danger"} dot>
      {test_ok ? "Test passed" : "Test failed"}
    </Badge>
  );
}

function ProviderActions({ provider }: { provider: WebProvider | undefined }) {
  const test = useTestWebProvider();
  const remove = useDeleteWebProvider();
  const [removing, setRemoving] = useState(false);
  if (!provider) {
    return null;
  }
  const label = LABELS[provider.kind];
  return (
    <>
      <Button
        type="button"
        variant="secondary"
        disabled={test.isPending}
        onClick={() =>
          test.mutate(provider.kind, {
            onSuccess: (tested) =>
              tested.test_ok
                ? toast.success(`${label} answered.`)
                : toast.error(`${label} did not answer.`),
          })
        }
      >
        Test
      </Button>
      <Button type="button" variant="ghost" className="ms-auto" onClick={() => setRemoving(true)}>
        Remove
      </Button>
      {test.isError && (
        <div className="basis-full">
          <ErrorText>{test.error.message}</ErrorText>
        </div>
      )}
      <ConfirmDialog
        open={removing}
        onOpenChange={(next) => {
          if (!next) remove.reset();
          setRemoving(next);
        }}
        title={`Remove ${label}?`}
        description="Workspaces that search through it have no web search until another provider is chosen."
        confirmLabel="Remove"
        pending={remove.isPending}
        error={remove.error}
        onConfirm={() =>
          remove.mutate(provider.kind, { onSuccess: () => setRemoving(false) })
        }
      />
    </>
  );
}

function ProviderHead({
  provider,
  label,
  kind,
  children,
}: {
  provider: WebProvider | undefined;
  label: string;
  kind: string;
  children: ReactNode;
}) {
  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="font-semibold">{label}</h3>
        <Badge variant="outline" className="bg-surface ring-border">{kind}</Badge>
        {provider && <TestStatus provider={provider} />}
      </div>
      <p className="text-muted-foreground">{children}</p>
      {provider?.test_error && (
        <p className="text-sm text-danger-strong">{provider.test_error}</p>
      )}
    </>
  );
}

const providerCardClasses =
  "flex flex-col gap-3 rounded-pill border border-border bg-surface-raised px-5 py-4";

function SearxngForm({ provider }: { provider: WebProvider | undefined }) {
  const save = useSaveWebProvider();

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    save.mutate(
      {
        kind: "searxng",
        body: { base_url: String(form.get("base_url") ?? "").trim() },
      },
      { onSuccess: () => toast.success("SearXNG saved.") },
    );
  }

  return (
    <form onSubmit={onSubmit} aria-label="SearXNG" className={providerCardClasses}>
      <ProviderHead provider={provider} label="SearXNG" kind="Internal">
        Your self-hosted SearXNG server, no API key. Turn on its JSON output:
        add <code className="font-mono text-xs">json</code> under{" "}
        <code className="font-mono text-xs">search.formats</code> in its settings.yml.
      </ProviderHead>
      <label className={labelClasses}>
        SearXNG URL
        <Input
          name="base_url"
          className="h-8 font-mono"
          placeholder="http://searxng:8080"
          defaultValue={provider?.base_url ?? ""}
          required
        />
      </label>
      {save.isError && <ErrorText>{save.error.message}</ErrorText>}
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" variant="primary" disabled={save.isPending}>
          {provider ? "Save" : "Register"}
        </Button>
        <ProviderActions provider={provider} />
      </div>
    </form>
  );
}

function LangSearchForm({ provider }: { provider: WebProvider | undefined }) {
  const save = useSaveWebProvider();

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const apiKey = String(form.get("api_key") ?? "").trim();
    // Left empty: keep the saved key (the API then leaves it as it is).
    save.mutate(
      { kind: "langsearch", body: apiKey ? { api_key: apiKey } : {} },
      { onSuccess: () => toast.success("LangSearch saved.") },
    );
  }

  return (
    <form onSubmit={onSubmit} aria-label="LangSearch" className={providerCardClasses}>
      <ProviderHead provider={provider} label="LangSearch" kind="External">
        A cloud search API with a free tier. Queries go to LangSearch under
        this installation&apos;s key; internal-only Workspaces never use it.
      </ProviderHead>
      <label className={labelClasses}>
        API key
        <Input
          name="api_key"
          type="password"
          className="h-8"
          autoComplete="new-password"
          placeholder={
            provider?.has_api_key ? "Saved: leave empty to keep it" : ""
          }
          required={!provider?.has_api_key}
        />
      </label>
      {save.isError && <ErrorText>{save.error.message}</ErrorText>}
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" variant="primary" disabled={save.isPending}>
          {provider ? "Save" : "Register"}
        </Button>
        <ProviderActions provider={provider} />
      </div>
    </form>
  );
}
