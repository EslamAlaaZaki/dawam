"use client";

import { Search } from "lucide-react";
import { useState } from "react";

import { useLayerModel } from "../api/dwDiagram";
import type { ModelLayer } from "../api/dwGeneration";
import { piiMarkLabel, usePiiMarks } from "../api/piiView";
import { Badge } from "../components/ui/badge";
import { Input } from "../components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "../components/ui/table";
import { StarDiagram } from "../diagrams/StarDiagram";
import { linksOf } from "../diagrams/starModel";
import { Loading } from "../shell/Loading";
import { ModelTableDetails } from "./ModelTableDetails";
import { EmptyState, ErrorText, Hint, TableCard } from "./parts";
import { RelationshipVisual } from "./RelationshipVisual";
import { Segmented } from "./SourceErDiagram";

/**
 * Model > Diagram: the Layer's star diagram (stories 94, 95) under the ER diagram page's
 * toolbar (search, Keys only / All columns, All lines / On hover), then its relationships as
 * the ER diagram lists them.
 * As on the ER diagram, tables can be dragged and a click opens a table's details in a dialog
 * (columns with their descriptions, relationships), from which Open in Tables edits it. A Mart
 * diagram also draws, dashed, the Core dimensions it references.
 */
export function ModelDiagram({
  workspaceId,
  layer,
  onOpen,
}: {
  workspaceId: string;
  layer: ModelLayer;
  onOpen: (tableId: string) => void;
}) {
  const model = useLayerModel(workspaceId, layer);
  const pii = usePiiMarks(workspaceId);
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<"keys" | "all">("keys");
  const [lines, setLines] = useState<"all" | "hover">("all");
  const [openId, setOpenId] = useState<string | null>(null);

  if (model.isPending) {
    return <Loading label="Loading diagram…" className="p-0" />;
  }
  if (model.error) {
    return <ErrorText>Could not load the diagram: {model.error.message}</ErrorText>;
  }
  const own = model.tables.filter((t) => t.layer === layer);
  const referenced = new Set(own.flatMap((t) => t.columns.map((c) => c.references_table_id)));
  const external = model.tables.filter((t) => t.layer !== layer && referenced.has(t.id));
  const tables = [...own, ...external];
  const links = linksOf(tables);
  const marked = tables.flatMap((t) =>
    t.columns.filter((c) => pii.get(c.id)?.kind === "derived").map((c) => ({ t, c })),
  );
  const influenced = tables.filter((t) => pii.get(t.id)?.kind === "influenced");

  return (
    <div className="flex flex-col gap-3">
      <div className="overflow-hidden rounded-pill border border-border bg-surface">
        <div className="flex flex-wrap items-center gap-2 border-b border-border bg-surface-raised px-2.5 py-2">
          <div className="relative w-64 max-w-full">
            <Search
              aria-hidden
              className="pointer-events-none absolute start-2.5 top-2 size-4 text-subtle-foreground"
            />
            <Input
              type="search"
              aria-label="Search tables or columns"
              placeholder="Search tables or columns"
              className="h-8 ps-8 text-sm"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </div>
          <span className="flex-1" />
          <Segmented
            label="Columns shown"
            value={mode}
            onChange={setMode}
            options={[
              { value: "keys", label: "Keys only" },
              { value: "all", label: "All columns" },
            ]}
          />
          <Segmented
            label="Relationship lines"
            value={lines}
            onChange={setLines}
            options={[
              { value: "all", label: "All lines", title: "Draw every relationship line" },
              { value: "hover", label: "On hover", title: "Draw only the hovered table's lines" },
            ]}
          />
        </div>
        <StarDiagram
          tables={tables}
          pii={pii}
          allColumns={mode === "all"}
          linesOnHover={lines === "hover"}
          query={query}
          external={new Set(external.map((t) => t.id))}
          onOpen={setOpenId}
        />
      </div>
      <ModelTableDetails
        table={tables.find((t) => t.id === openId) ?? null}
        tables={new Map(tables.map((t) => [t.id, t]))}
        onClose={() => setOpenId(null)}
        onOpenTable={setOpenId}
        onEdit={
          tables.find((t) => t.id === openId)?.layer === layer
            ? (id) => {
                setOpenId(null);
                onOpen(id);
              }
            : undefined
        }
      />
      <p className="m-0 text-xs text-subtle-foreground">
        Drag a table to move it. Click a table to see its columns and relationships.
        {layer === "mart" && " Dashed tables are Core dimensions this Layer references."}
      </p>
      {(marked.length > 0 || influenced.length > 0) && (
        <ul aria-label="PII in the model" className="font-mono text-mono text-muted-foreground">
          {marked.map(({ t, c }) => (
            <li key={c.id}>
              {t.name}.{c.name} ({piiMarkLabel(pii.get(c.id)!)})
            </li>
          ))}
          {influenced.map((t) => (
            <li key={t.id}>{t.name} (PII-influenced)</li>
          ))}
        </ul>
      )}
      <section aria-labelledby="model-relationships" className="mt-3 flex flex-col gap-3">
        <div className="flex flex-col gap-1">
          <h4 id="model-relationships" className="flex items-center gap-2 text-lg font-semibold">
            Relationships
            <Badge className="tabular-nums">{links.length}</Badge>
          </h4>
          <Hint>
            The foreign keys between this Layer&apos;s tables
            {layer === "mart" && ", and to the Core dimensions it references"}. Each points from a
            fact&apos;s or dimension&apos;s key column to the key of the table it references.
          </Hint>
        </div>
        {links.length === 0 ? (
          <EmptyState>No relationships yet.</EmptyState>
        ) : (
          <TableCard>
            <Table aria-label="Relationships">
              <TableHeader>
                <TableRow>
                  <TableHead>Relationship</TableHead>
                  <TableHead>Role</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {links.map((l) => {
                  const column = l.from.columns.find((c) => c.id === l.id);
                  const key =
                    l.to.columns.find((c) => c.role === "sk") ??
                    l.to.columns.find((c) => c.role === "nk");
                  return (
                    <TableRow key={l.id}>
                      <TableCell className="whitespace-normal">
                        <RelationshipVisual
                          from={{
                            tableId: l.from.id,
                            schema: l.from.layer,
                            table: l.from.name,
                            columns: column?.name ?? l.label,
                            tag: "FK",
                          }}
                          to={{
                            tableId: l.to.id,
                            schema: l.to.layer,
                            table: l.to.name,
                            columns: key?.name ?? "key",
                            tag: "PK",
                          }}
                          cardinality="N:1"
                          onOpenTable={setOpenId}
                        />
                      </TableCell>
                      <TableCell mono>
                        {column?.role_name ?? (
                          <span className="font-sans text-subtle-foreground">—</span>
                        )}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </TableCard>
        )}
      </section>
    </div>
  );
}
