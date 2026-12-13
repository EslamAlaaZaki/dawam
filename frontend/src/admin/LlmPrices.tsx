import { Pencil, Plus, Trash2 } from "lucide-react";
import { useState, type FormEvent } from "react";

import { useLlmProviders } from "../api/llm";
import { useClearLlmModelPrice, useLlmModelPrices, useSetLlmModelPrice, type LlmModelPrice } from "../api/llmSettings";
import { EntityRowMenu } from "../components/entity/EntityTable";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { Loading } from "../shell/Loading";
import { AdminFormDialog, ErrorText, labelClasses, TableCard } from "./parts";

const rates = [
  { field: "input_per_million", label: "Input" },
  { field: "output_per_million", label: "Output" },
  { field: "cached_input_per_million", label: "Cached input" },
] as const;
const rateFormat = new Intl.NumberFormat("en", { minimumFractionDigits: 2, maximumFractionDigits: 6 });

type PriceEditor = { model?: string; price?: LlmModelPrice };

export function PricesSection() {
  const prices = useLlmModelPrices();
  const providers = useLlmProviders();
  const clear = useClearLlmModelPrice();
  const [editor, setEditor] = useState<PriceEditor | null>(null);
  const savedPrices = prices.data?.prices ?? [];
  const byName = new Map(savedPrices.map((price) => [price.model_name, price]));
  const registered = (providers.data ?? []).flatMap((provider) =>
    provider.models.map((model) => ({
      id: model.id,
      name: model.name,
      provider,
      price: byName.get(model.name),
    })),
  );
  const registeredNames = new Set(registered.map((model) => model.name));
  const savedOnly = savedPrices
    .filter((price) => !registeredNames.has(price.model_name))
    .map((price) => ({ id: price.model_name, name: price.model_name, provider: null, price }));
  const unpriced = registered.filter((model) => !model.price).length;

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center gap-3">
        <p className="flex-1 text-muted-foreground">
          Price per million tokens. Prices turn usage into cost and feed the cost limits.
        </p>
        <Button type="button" onClick={() => setEditor({})}><Plus aria-hidden /> Add price</Button>
      </div>
      {(prices.isPending || providers.isPending) && <Loading />}
      {prices.isError && <ErrorText>Could not load the prices.</ErrorText>}
      {providers.isError && <ErrorText>Could not load the registered models.</ErrorText>}
      {prices.data && unpriced > 0 && (
        <div role="status" className="flex items-center gap-2.5 rounded-pill bg-warning-subtle px-3.5 py-2.5 text-warning-strong">
          <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-warning" />
          <span>
            <strong className="font-semibold">{unpriced} {unpriced === 1 ? "model has" : "models have"} no price.</strong>{" "}
            {unpriced === 1 ? "Its" : "Their"} cost shows as unknown and doesn&apos;t count toward cost limits.
          </span>
        </div>
      )}
      {prices.data && !providers.isPending && (providers.data || savedOnly.length > 0) && (
        <TableCard>
          <Table aria-label="Model prices" className="[&_thead_th]:h-9 [&_tbody_td]:h-12">
            <TableHeader>
              <TableRow>
                <TableHead className="w-1/5">Model</TableHead>
                <TableHead className="w-1/5">Provider</TableHead>
                {rates.map(({ field, label }) => <TableHead key={field} className="w-1/6 text-right">{label}</TableHead>)}
                <TableHead className="w-1/10"><span className="sr-only">Actions</span></TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {[...registered, ...savedOnly].map(({ id, name, provider, price }) => (
                <TableRow key={provider ? id : "unregistered:" + id}>
                  <TableCell mono role="rowheader" className="text-sm font-medium">
                    <span className="block max-w-52 truncate" title={name}>{name}</span>
                  </TableCell>
                  <TableCell>
                    {provider ? (
                      <div className="flex items-baseline gap-1">
                        <span className="max-w-40 truncate" title={provider.name}>{provider.name}</span>
                        <span className="text-sm text-subtle-foreground">· {provider.internal ? "Internal" : "External"}</span>
                      </div>
                    ) : (
                      <Badge variant="outline" className="bg-surface ring-border">
                        {providers.data ? "Not registered" : "Provider unavailable"}
                      </Badge>
                    )}
                  </TableCell>
                  {price ? rates.map(({ field }) => (
                    <TableCell numeric key={field}>
                      <span className="me-1.5 text-xs text-subtle-foreground">{price.currency}</span>
                      {rateFormat.format(Number(price[field]))}
                    </TableCell>
                  )) : (
                    <TableCell numeric colSpan={3} className="text-warning-strong">No price: cost unknown</TableCell>
                  )}
                  <TableCell numeric>
                    {price ? (
                      <EntityRowMenu name={name} items={[
                        { label: "Edit price", icon: Pencil, opensDialog: true, onSelect: () => setEditor({ model: name, price }) },
                        { label: "Remove price", icon: Trash2, danger: true, disabled: clear.isPending, onSelect: () => clear.mutate(name) },
                      ]} />
                    ) : (
                      <Button type="button" variant="ghost" className="border-0 px-0 text-primary hover:bg-transparent hover:text-primary-hover hover:underline" onClick={() => setEditor({ model: name })}>
                        Set price
                      </Button>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
          {clear.isError && <div className="px-3 py-2"><ErrorText>{clear.error.message}</ErrorText></div>}
        </TableCard>
      )}
      {prices.data && providers.data && (
        <p className="text-sm text-muted-foreground">
          Every registered model is listed, priced or not. A price saved for a model name no longer registered stays at the bottom as &quot;Not registered&quot;.
        </p>
      )}
      {editor && <PriceDialog editor={editor} onClose={() => setEditor(null)} />}
    </div>
  );
}

function PriceDialog({ editor, onClose }: { editor: PriceEditor; onClose: () => void }) {
  const setPrice = useSetLlmModelPrice();
  const { model, price } = editor;

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setPrice.mutate(
      {
        model_name: String(data.get("model_name")).trim(),
        currency: String(data.get("currency")).trim().toUpperCase(),
        input_per_million: String(data.get("input_per_million")),
        output_per_million: String(data.get("output_per_million")),
        cached_input_per_million: String(data.get("cached_input_per_million")),
      },
      { onSuccess: onClose },
    );
  }

  return (
    <AdminFormDialog
      title="Set price"
      description="Per million tokens. Saving a model that already has a price replaces it."
      saveLabel="Save price"
      pending={setPrice.isPending}
      error={setPrice.error}
      onClose={onClose}
      onSubmit={onSubmit}
    >
      <div className="space-y-1.5">
        <label className={labelClasses}>
          Model
          <Input
            name="model_name"
            required
            readOnly={model !== undefined}
            defaultValue={model ?? ""}
            className="h-8 font-mono"
            aria-describedby="price-model-help"
          />
        </label>
        <p id="price-model-help" className="text-xs text-subtle-foreground">
          Filled in from the row; free text after &quot;Add price&quot;.
        </p>
      </div>
      <label className={labelClasses}>
        Currency
        <Input name="currency" required maxLength={3} defaultValue={price?.currency ?? "USD"} className="h-8 w-19 uppercase" />
      </label>
      <fieldset>
        <legend className="mb-2 text-xs font-medium text-muted-foreground">Price per million tokens</legend>
        <div className="grid grid-cols-3 gap-2">
          {rates.map(({ field, label }) => (
            <label key={field} className={labelClasses}>
              {label}
              <Input name={field} type="number" min={0} step="any" required defaultValue={price ? Number(price[field]) : ""} className="h-8 min-w-0 tabular-nums" />
            </label>
          ))}
        </div>
      </fieldset>
    </AdminFormDialog>
  );
}
