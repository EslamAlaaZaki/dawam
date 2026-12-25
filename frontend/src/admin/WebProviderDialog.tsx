"use client";

import { Plus, X } from "lucide-react";
import { Fragment, useEffect, useRef, useState, type FormEvent } from "react";

import {
  useSaveWebProvider, useTestWebDraft, type DraftResult, type SearchConfig, type ReaderConfig,
  type WebProvider, type WebProviderInput, type WebSettings,
} from "../api/web";
import { ApiError } from "../api/client";
import { useReturnFocus } from "../components/entity/useReturnFocus";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Checkbox } from "../components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "../components/ui/dialog";
import { FieldSelect } from "../components/ui/field-select";
import { Input } from "../components/ui/input";
import { toast } from "../components/ui/sonner";
import { cn } from "../lib/utils";
import { ErrorText, labelClasses, WarningNote } from "./parts";

const wide = "w-[min(680px,calc(100%-2rem))]";
const hint = "text-xs font-normal text-muted-foreground";
const group = "flex flex-col gap-3 border-t border-border pt-3.5 text-sm";
const pair = "grid grid-cols-2 gap-3";
type Preset = WebSettings["presets"][number] | WebSettings["reader_presets"][number];

function Picker({reading,saved, choose}: {reading:boolean;saved: WebSettings; choose: (kind: string) => void}) {
  const providers = reading ? saved.readers : saved.providers;
  const groups: [string, Pick<Preset, "kind" | "label" | "about">[]][] = reading ? [
    ["Your own server", [{kind:"crawl4ai", label:"Crawl4AI", about:"Your own server with a real browser. No PDF."}]],
    ["Online services", [
      {kind:"jina", label:"Jina Reader", about:"Works without a key. Reads PDF."},
      ...saved.reader_presets,
    ]],
    ["Not listed?", [{kind:"custom", label:"Custom", about:"Any other service that takes a page link and gives back its text."}]],
  ] : [
    ["Your own server", [{kind:"searxng", label:"SearXNG", about:"Your own server. No key."}]],
    ["Search services", [
      {kind:"langsearch", label:"LangSearch", about:"Cloud search with a free tier."},
      ...saved.presets.filter(p => p.kind !== "serper"),
    ]],
    ["Google results", saved.presets.filter(p => p.kind === "serper")],
    ["Not listed?", [{kind:"custom", label:"Custom", about:"Any other search API that takes one request with a key and answers with JSON."}]],
  ];
  return (
    <>
      <DialogHeader>
        <DialogTitle className="text-base">{reading ? "Add a page reader" : "Add a search provider"}</DialogTitle>
        <DialogDescription className="text-sm">Pick a service. For one that is not listed, pick Custom.</DialogDescription>
      </DialogHeader>
      {groups.map(([heading, services]) => (
        <section key={heading} className="flex flex-col gap-2">
          <h3 className="text-sm font-medium text-muted-foreground">{heading}</h3>
          <div className="grid grid-cols-3 gap-2">
            {services.map(({kind, label, about}) => {
              const added = providers.some(p => p.kind === kind);
              const full = kind === "custom" && providers.filter(p => p.kind.startsWith("custom-")).length >= 20;
              return (
                <Button key={kind} type="button" disabled={added || full} onClick={() => choose(kind)}
                  className={cn("h-auto flex-col items-start justify-start gap-1 rounded-pill border-border p-3 text-start whitespace-normal hover:border-border-strong", kind === "custom" && "col-span-full")}>
                  <span className="flex w-full items-center justify-between">{label}{added && <Badge variant="neutral">Added</Badge>}</span>
                  <span className="text-sm font-normal text-muted-foreground">{about}</span>
                </Button>
              );
            })}
          </div>
        </section>
      ))}
    </>
  );
}

function CallDetails({preset}: {preset: Preset}) {
  const c = preset.config;
  return (
    <details className="text-sm text-muted-foreground">
      <summary className="cursor-pointer">How DAWAM calls it</summary>
      <dl className="mt-2 grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1 rounded-md border border-border bg-surface p-3 text-xs [&_dd]:font-mono [&_dd]:wrap-anywhere [&_dd]:text-foreground">
        <dt>Request</dt><dd>{c.method} {preset.base_url}</dd>
        <dt>Key</dt><dd>{c.key_name}{c.prefix && ": " + c.prefix}</dd>
        <dt>{"format" in c ? "Page link" : "Search text"}</dt><dd>{c.query_field || "in the address"}{c.query_list && " (as a list)"}</dd>
        {c.fixed?.map(f => (
          <Fragment key={f.place + f.name}>
            <dt>Fixed {f.place === "header" ? "header" : "field"}</dt><dd>{f.name}: {f.value}</dd>
          </Fragment>
        ))}
        {"format" in c ? <><dt>Answer</dt><dd>{c.format === "text" ? "plain text" : c.text_path}</dd></> : <>
        <dt>Results</dt><dd>{c.results_path}</dd>
        <dt>Title, link, text</dt><dd>{c.title_path}, {c.link_path}, {c.text_path}</dd></>}
      </dl>
    </details>
  );
}

function Result({result,reading}: {result: DraftResult;reading:boolean}) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => { box.current?.scrollIntoView?.({block:"nearest"}); }, [result]);
  return (
    <div ref={box} role="status" className={cn("flex flex-col gap-2.5 rounded-pill border p-3 wrap-anywhere", result.error ? "border-danger" : "border-border")}>
      {result.error ? (
        <ErrorText>{result.error.split("`").map((s,i) => i % 2 ? <code className="font-mono" key={i}>{s}</code> : s)}</ErrorText>
      ) : (
        <div className="flex items-center gap-2">
          <Badge variant="success" dot>Test passed</Badge>
          <span className="text-sm text-muted-foreground">{reading ? "Read a sample page" : `${result.results.length} results for “latest PostgreSQL version”`}</span>
        </div>
      )}
      {result.warning && <WarningNote>{result.warning}</WarningNote>}
      {result.results.map((hit,i) => (
        <div key={i}>
          <b className="block font-medium">{hit.title}</b>
          <span className="font-mono text-sm text-primary">{hit.url}</span>
          <p className="text-sm text-muted-foreground">{hit.snippet}</p>
        </div>
      ))}
      {result.answer && (
        <details open={!!result.error}>
          <summary className="cursor-pointer text-sm text-muted-foreground">Answer from the service</summary>
          <pre tabIndex={0} className="mt-2 max-h-45 overflow-auto rounded-md border border-border bg-surface p-3 font-mono text-xs whitespace-pre-wrap">{result.answer}</pre>
        </details>
      )}
    </div>
  );
}

function KeyInput({hasSavedKey, optional, jina}: {hasSavedKey?: boolean; optional?: boolean;jina?:boolean}) {
  return (
    <label className={labelClasses}>API key
      <Input name="api_key" type="password" className="h-8" autoComplete="new-password"
        aria-label="API key" placeholder={hasSavedKey ? "Saved: leave empty to keep it" : ""}
        required={!optional && !hasSavedKey} />
      {optional && <small className={hint}>{jina ? "Optional. Without a key, all users share 20 pages a minute." : "Leave empty if the service needs no key."} It is stored encrypted.</small>}
    </label>
  );
}

function Field({label, name, placeholder, value, optional}: {
  label: string; name: string; placeholder: string; value?: string; optional?: boolean;
}) {
  return (
    <label className={labelClasses}>{label}
      <Input name={name} aria-label={label} placeholder={placeholder} defaultValue={value}
        className={cn("h-8", name !== "name" && "font-mono")} required={!optional} />
      {optional && name !== "key_name" && <small className={hint}>Optional</small>}
    </label>
  );
}

function CustomFields({reading,provider, reset}: {reading:boolean;provider?: WebProvider; reset: () => void}) {
  const c = provider?.config;
  const search = c && "results_path" in c ? c : null;
  const [method,setMethod] = useState(c?.method ?? (reading ? "POST" : "GET"));
  const [format,setFormat] = useState(c && "format" in c ? c.format : "json");
  const [address,setAddress] = useState(provider?.base_url ?? "");
  const [place,setPlace] = useState(c?.key_place ?? "header");
  const [fixed,setFixed] = useState((c?.fixed ?? []).map((f,id) => ({...f,id})));
  const next = useRef(fixed.length);
  const post = method === "POST";
  const header = place === "header";
  return (
    <>
      <Field label="Name" name="name" placeholder="NewSearch" value={provider?.label} />
      <div className="flex gap-3">
        <label className={cn(labelClasses,"w-25 shrink-0")}>Method
          <FieldSelect name="method" value={method} mono options={[{value:"GET",label:"GET"},{value:"POST",label:"POST"}]}
            onValueChange={v => {
              reset();
              setMethod(v as SearchConfig["method"]);
              if (v === "GET" && place === "body") setPlace("header");
            }} />
        </label>
        <label className={cn(labelClasses,"flex-1")}>Address
          <Input aria-label="Address" name="base_url" className="h-8 font-mono" required
            value={address} onChange={event=>setAddress(event.target.value)}
            placeholder={reading ? "https://api.example.com/read" : "https://api.example.com/search"} />
          {reading && <small className={hint}>If the page link is part of the address, write <code className="font-mono">{"{url}"}</code> in its place.</small>}
        </label>
      </div>
      <fieldset className={group}>
        <legend className="float-start w-full font-semibold">API key</legend>
        <KeyInput hasSavedKey={provider?.has_api_key} optional />
        <div className={header ? "grid grid-cols-3 gap-3" : pair}>
          <label className={labelClasses}>Send the key in
            <FieldSelect name="key_place" value={place} options={[
              {value:"header",label:"Header"}, {value:"url",label:"URL"},
              ...(post ? [{value:"body",label:"Request body"}] : []),
            ]} onValueChange={v => { reset(); setPlace(v as SearchConfig["key_place"]); }} />
          </label>
          <Field label={header ? "Header name" : place === "url" ? "URL parameter" : "Body field"}
            name="key_name" placeholder={header ? "X-Api-Key" : "api_key"} value={c?.key_name} optional />
          {header && <Field label="Text before the key" name="prefix" placeholder="Bearer" value={c?.prefix} optional />}
        </div>
      </fieldset>
      <fieldset className={group}>
        <legend className="float-start w-full font-semibold">Request
          <span className="block font-normal text-muted-foreground">What the service calls each value.</span>
        </legend>
        {reading ? (
          <label className={labelClasses}>Page link field
            <Input className="h-8 font-mono" aria-label="Page link field" name="query_field" placeholder="url"
              defaultValue={c?.query_field} required={!address.includes("{url}")} />
            <small className={hint}>Leave empty when the address has {"{url}"} in it.</small>
          </label>
        ) : <div className={pair}>
          <Field label="Search text field" name="query_field" placeholder="q" value={c?.query_field} />
          <Field label="Number of results field" name="count_field" placeholder="count" value={search?.count_field} optional />
        </div>}
        {post && <label className="flex gap-2">
          <Checkbox name="query_list" defaultChecked={c?.query_list} onCheckedChange={reset} />
          <span>Send the {reading ? "page link" : "search text"} as a list<small className={cn(hint,"block")}>For services that accept several {reading ? "links" : "searches"} at once.</small></span>
        </label>}
        {fixed.map(f => (
          <div key={f.id} className="flex items-center gap-2 font-mono">
            <FieldSelect aria-label="Where the field goes" name="fixed_place" defaultValue={f.place} className="w-30 shrink-0"
              options={[{value:"request",label:"Request"},{value:"header",label:"Header"}]} onValueChange={reset} />
            <Input className="font-mono" aria-label="Extra field name" name="fixed_name" placeholder="name" defaultValue={f.name} required />
            <Input className="font-mono" aria-label="Extra field value" name="fixed_value" placeholder="value" defaultValue={f.value} />
            <Button type="button" size="icon" variant="ghost" aria-label="Remove field"
              onClick={() => { reset(); setFixed(fixed.filter(x => x.id !== f.id)); }}><X /></Button>
          </div>
        ))}
        <Button type="button" className="self-start" onClick={() => {
          reset();
          setFixed([...fixed,{id:next.current++,name:"",value:"",place:"request"}]);
        }}><Plus />Add a fixed field</Button>
      </fieldset>
      <fieldset className={group}>
        <legend className="float-start w-full font-semibold">Answer
          <span className="block font-normal text-muted-foreground">{reading
            ? "Where to find the page text. Use dots for nested fields and a number for a place in a list, such as results.0.text."
            : "Where to find the results in the JSON. Use dots for nested fields. Text can be one value or a list."}</span>
        </legend>
        {reading ? <>
          <label className={labelClasses}>The service answers with
            <FieldSelect name="format" value={format} options={[{value:"json",label:"JSON"},{value:"text",label:"Plain text"}]}
              onValueChange={v=>{reset();setFormat(v as ReaderConfig["format"]);}} />
          </label>
          {format === "json" && <div className={pair}>
            <Field label="Text field" name="text_path" placeholder="data.content" value={c?.text_path} />
            <Field label="Title field" name="title_path" placeholder="data.title" value={c?.title_path} optional />
          </div>}
        </> : <div className={pair}>
          <Field label="List of results" name="results_path" placeholder="data.results" value={search?.results_path} />
          <Field label="Link field" name="link_path" placeholder="url" value={search?.link_path} />
          <Field label="Title field" name="title_path" placeholder="title" value={c?.title_path} />
          <Field label="Text field" name="text_path" placeholder="snippet" value={c?.text_path} />
        </div>}
      </fieldset>
      <div className={group}>
        <label className="flex gap-2">
          <Checkbox name="internal" defaultChecked={provider?.internal} onCheckedChange={reset} />
          <span>This service runs inside our network<small className={cn(hint,"block")}>Marks it internal, so internal-only Workspaces may use it.</small></span>
        </label>
      </div>
    </>
  );
}

function providerInput(form: FormData, kind:string, reading:boolean, deploymentUrl?:string): WebProviderInput {
  const read = (name: string) => String(form.get(name) ?? "").trim();
  if (kind==="searxng") return {base_url:read("base_url")};
  const key = read("api_key") ? {api_key:read("api_key")} : {};
  if (kind==="crawl4ai") {
    const url=read("base_url");
    return deploymentUrl === url ? key : {...key,base_url:url};
  }
  if (kind!=="custom" && !kind.startsWith("custom-")) return key;
  const places = form.getAll("fixed_place");
  const values = form.getAll("fixed_value");
  const details = {...key, name:read("name"), base_url:read("base_url"), internal:form.has("internal")};
  const config: Omit<ReaderConfig,"format"> = {
    method: read("method") as SearchConfig["method"],
    key_place: read("key_place") as SearchConfig["key_place"],
    key_name: read("key_name"), prefix: read("prefix"),
    query_field:read("query_field"), query_list:form.has("query_list"),
    title_path:read("title_path"), text_path:read("text_path"),
    fixed:form.getAll("fixed_name").map((name,i) => ({
      name:String(name).trim(), place:places[i] === "header" ? "header" : "request", value:String(values[i]),
    })),
  };
  if (reading) return {...details,config:{...config,format:read("format") as ReaderConfig["format"]}};
  return {...details,config:{...config,
    count_field:read("count_field"),results_path:read("results_path"),link_path:read("link_path"),
  }};
}

const jinaDetails: Preset = {
  kind:"jina", label:"Jina Reader",about:"Works without a key. Reads PDF.",base_url:"https://r.jina.ai/{url}",
  config:{method:"GET",key_place:"header",key_name:"Authorization",prefix:"Bearer",query_field:"",query_list:false,format:"text",text_path:"",title_path:""},
};

export function ProviderDialog({reading,initial,saved,onClose}: {
  reading:boolean;
  initial:string; saved:WebSettings; onClose:()=>void;
}) {
  const [kind,choose] = useState(initial);
  const save = useSaveWebProvider(reading);
  const test = useTestWebDraft(reading);
  const returnFocus = useReturnFocus(true);
  const provider = (reading ? saved.readers : saved.providers).find(p => p.kind === kind);
  const preset = kind==="jina" ? jinaDetails : (reading ? saved.reader_presets : saved.presets).find(p => p.kind === kind);
  const custom = kind === "custom" || kind.startsWith("custom-");
  const searxng = kind === "searxng";
  const browser = kind==="crawl4ai";
  // Once edited, even the same URL is an explicit override without the deployment token.
  const [urlEdited, setUrlEdited] = useState(false);
  const deploymentUrl = !urlEdited && provider && "url_from_env" in provider && provider.url_from_env
    ? provider.base_url : undefined;
  const hasSavedKey = provider?.has_api_key && !(browser && urlEdited && "key_from_env" in provider && provider.key_from_env);
  const label = provider?.label ?? preset?.label ?? (browser ? "Crawl4AI" : searxng ? "SearXNG" : "LangSearch");
  const title = provider
    ? (custom || searxng || browser ? "Edit " + label : (provider.has_api_key ? "Change " : "Add a ") + label + " key")
    : custom ? (reading ? "Add a custom reader" : "Add a custom provider") : "Set up " + label;
  const busy = save.isPending || test.isPending;
  const error = save.error ?? test.error;
  const fields = error instanceof ApiError ? error.details?.fields : undefined;
  const message = Array.isArray(fields) && typeof fields[0]?.message === "string"
    ? fields[0].message.replace(/^Value error, /, "")
    : error?.message;

  function reset() {
    if (!test.isIdle) test.reset();
    if (save.isError) save.reset();
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const body = providerInput(form,kind,reading,deploymentUrl);
    save.mutate({kind, body:{...body,test_token:test.data?.test_token}}, {
      onSuccess: () => {
        toast.success((body.name ?? label) + " saved.");
        onClose();
      },
    });
  }

  return (
    <Dialog open onOpenChange={open => { if (!open && !save.isPending) onClose(); }}>
      <DialogContent key={kind} onCloseAutoFocus={returnFocus}
        className={kind === "pick" ? wide : cn("gap-0 overflow-hidden p-0",custom && wide)}>
        {kind === "pick" ? <Picker reading={reading} saved={saved} choose={choose} /> : (
          <>
            <DialogHeader className="px-5 pt-5 pe-12">
              <DialogTitle className="text-base">{title}</DialogTitle>
              <DialogDescription className="text-sm">
                {custom ? "Copy these details from the API documentation of the service, then test it." : searxng ? (
                  <>Your self-hosted SearXNG server, no API key. Turn on its JSON output: add{" "}
                    <code className="font-mono text-xs">json</code> under{" "}
                    <code className="font-mono text-xs">search.formats</code> in its settings.yml.</>
                ) : browser ? "Your own Crawl4AI server, a real browser inside your network."
                  : reading ? `Page links go to ${label}, which opens the page and sends back its text. Internal-only Workspaces never use it.`
                  : `Queries go to ${label} under this installation's key. Internal-only Workspaces never use it.`}
              </DialogDescription>
            </DialogHeader>
            <form className="flex min-h-0 flex-col" onSubmit={submit} onInput={event => {
              if (browser && event.target instanceof HTMLInputElement && event.target.name === "base_url") {
                setUrlEdited(true);
              }
              reset();
            }}>
              <div className="flex min-h-0 flex-col gap-3.5 overflow-y-auto px-5 py-4">
                <fieldset className="flex min-w-0 shrink-0 flex-col gap-3.5" disabled={busy}>
                  {custom ? <CustomFields reading={reading} provider={provider} reset={reset} /> : searxng ? (
                    <Field name="base_url" label="SearXNG URL" placeholder="http://searxng:8080" value={provider?.base_url} />
                  ) : <>
                    {browser && <Field name="base_url" label="Crawl4AI URL" placeholder="http://crawl4ai:11235" value={provider?.base_url} />}
                    <KeyInput hasSavedKey={hasSavedKey} optional={browser || kind==="jina"} jina={kind==="jina"} />
                  </>}
                  {preset && <CallDetails preset={preset} />}
                </fieldset>
                {message && <ErrorText>{message}</ErrorText>}
                {test.isPending && <p role="status">{reading ? "Reading a sample page…" : "Searching for “latest PostgreSQL version”…"}</p>}
                {test.data && <Result reading={reading} result={test.data} />}
              </div>
              <DialogFooter className="border-t border-border bg-surface px-5 py-3">
                <Button type="button" className="me-auto" disabled={busy} onClick={event => {
                  const form = event.currentTarget.form;
                  if (form?.reportValidity()) test.mutate({kind,...providerInput(new FormData(form),kind,reading,deploymentUrl)});
                }}>Test</Button>
                <Button type="button" onClick={onClose} disabled={save.isPending}>Cancel</Button>
                <Button type="submit" variant="primary" disabled={busy}>Save</Button>
              </DialogFooter>
            </form>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
