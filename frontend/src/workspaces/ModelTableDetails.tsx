"use client";

import { ExternalLink } from "lucide-react";
import type { ReactNode } from "react";

import { ADDITIVITY_LABELS, FACT_TYPE_LABELS, hasIndexes, type DwTable } from "../api/dwModel";
import { NO_PII, type PiiMarks } from "../api/piiView";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "../components/ui/dialog";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "../components/ui/table";
import { typeText } from "../lib/typeText";
import { PiiDerivedIcon } from "./mappingParts";
import { tableRelationships } from "./modelRelationships";
import { ROLES } from "./modelRoles";
import { Hint, TableCard, h5Classes, linkButtonClasses } from "./parts";

const KIND_LABELS: Record<DwTable["kind"], string> = {
  fact: "Fact",
  dimension: "Dimension",
  bridge: "Bridge",
  generated: "Generated",
};

const SCD_LABELS: Record<number, string> = {
  0: "SCD 0 (fixed)",
  1: "SCD 1 (overwrite)",
  2: "SCD 2 (keep history)",
};

function Section({ title, empty, children }: { title: string; empty: boolean; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <h4 className={h5Classes}>{title}</h4>
      {empty ? <Hint>None.</Hint> : <TableCard>{children}</TableCard>}
    </section>
  );
}

/**
 * A Core or Mart table's details from Model > Diagram, as the ER diagram shows a source
 * table's: its columns (type, nullability, role, details, description) and its relationships
 * in and out. A related table's name opens that table's details; Open in Tables opens it
 * where it is edited.
 */
export function ModelTableDetails({
  table,
  tables,
  onClose,
  onOpenTable,
  onEdit,
  platform,
  pii = NO_PII,
}: {
  table: DwTable | null;
  /** Every table the diagram draws, by id. */
  tables: ReadonlyMap<string, DwTable>;
  onClose: () => void;
  onOpenTable: (id: string) => void;
  /** Opens the table in Tables; left out for another Layer's table. */
  onEdit?: (id: string) => void;
  /** The target platform: its Indexes show only where indexes exist. */
  platform?: string;
  /** The PII view's marks by id: PII-derived columns get the PII icon. */
  pii?: PiiMarks;
}) {
  return (
    <Dialog open={table !== null} onOpenChange={(open) => !open && onClose()}>
      {table && (
        <DialogContent
          aria-describedby={undefined}
          className="w-[min(1040px,calc(100%-2rem))] gap-4"
        >
          <Details
            table={table}
            tables={tables}
            onOpenTable={onOpenTable}
            onEdit={onEdit}
            indexed={hasIndexes(platform)}
            pii={pii}
          />
        </DialogContent>
      )}
    </Dialog>
  );
}

function Details({
  table,
  tables,
  onOpenTable,
  onEdit,
  indexed,
  pii,
}: {
  table: DwTable;
  tables: ReadonlyMap<string, DwTable>;
  onOpenTable: (id: string) => void;
  onEdit?: (id: string) => void;
  indexed: boolean;
  pii: PiiMarks;
}) {
  const name = (t: DwTable) => `${t.layer}.${t.name}`;
  const link = (id: string | null | undefined) => {
    const target = id ? tables.get(id) : undefined;
    return target ? (
      <button type="button" className={linkButtonClasses} onClick={() => onOpenTable(target.id)}>
        {name(target)}
      </button>
    ) : (
      <span>another table</span>
    );
  };
  const { out, incoming } = tableRelationships(table, tables.values());
  const description = table.description;

  return (
    <>
      <DialogHeader>
        <DialogTitle className="font-mono break-all">{name(table)}</DialogTitle>
        <div className="flex flex-wrap items-center gap-2 text-sm text-subtle-foreground">
          <Badge variant="accent">{KIND_LABELS[table.kind]}</Badge>
          {table.kind === "dimension" && <Badge>SCD {table.scd_type}</Badge>}
          {table.kind === "dimension" && table.is_conformed && (
            <Badge variant="success" dot>
              Conformed
            </Badge>
          )}
          {table.is_aggregate && <Badge>Aggregate</Badge>}
          <span>
            {table.columns.length} {table.columns.length === 1 ? "column" : "columns"}
          </span>
          {table.kind === "fact" && table.fact_type && (
            <span>{FACT_TYPE_LABELS[table.fact_type]}</span>
          )}
          {table.kind === "dimension" && <span>{SCD_LABELS[table.scd_type ?? 1]}</span>}
          {onEdit && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="ms-auto"
              onClick={() => onEdit(table.id)}
            >
              Open in Tables
              <ExternalLink aria-hidden />
            </Button>
          )}
        </div>
      </DialogHeader>
      {table.kind === "fact" && (
        <p className="m-0 text-sm">
          <span className="font-medium">Grain: </span>
          <span className={table.grain ? "text-muted-foreground" : "text-subtle-foreground"}>
            {table.grain || "—"}
          </span>
        </p>
      )}
      <p className={description ? "m-0 text-muted-foreground" : "m-0 text-subtle-foreground"}>
        {description || "—"}
      </p>

      <Section title="Columns" empty={table.columns.length === 0}>
        <Table aria-label="Columns">
          <TableHeader>
            <TableRow>
              <TableHead>#</TableHead>
              <TableHead>Column</TableHead>
              <TableHead>Type</TableHead>
              <TableHead>Nullable</TableHead>
              <TableHead>Role</TableHead>
              <TableHead>Details</TableHead>
              <TableHead>Description</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {table.columns.map((column, i) => {
              const [roleLabel, roleVariant] = ROLES[column.role];
              return (
                <TableRow key={column.id}>
                  <TableCell className="text-subtle-foreground">{i + 1}</TableCell>
                  <TableCell mono className={column.is_system ? "" : "font-medium"}>
                    <span className="inline-flex items-center gap-1.5">
                      <PiiDerivedIcon mark={pii.get(column.id)} />
                      {column.name}
                    </span>
                  </TableCell>
                  <TableCell mono>{typeText(column.data_type)}</TableCell>
                  <TableCell>
                    {column.is_nullable ? (
                      <span className="text-subtle-foreground">YES</span>
                    ) : (
                      <span className="font-medium">NO</span>
                    )}
                  </TableCell>
                  <TableCell>
                    <Badge variant={roleVariant}>{roleLabel}</Badge>
                  </TableCell>
                  <TableCell>
                    <div className="flex flex-wrap items-center gap-1 text-muted-foreground">
                      {column.additivity && <span>{ADDITIVITY_LABELS[column.additivity]}</span>}
                      {column.references_table_id && (
                        <span className="font-mono text-mono">
                          → {link(column.references_table_id)}
                          {column.role_name ? ` (${column.role_name})` : ""}
                        </span>
                      )}
                      {column.lookup && (
                        <span>
                          lookup on{" "}
                          <span className="font-mono text-mono">
                            {column.lookup.nk_inputs.join(", ")}
                          </span>
                          {column.lookup.as_of_input && (
                            <>
                              {" "}
                              as of{" "}
                              <span className="font-mono text-mono">
                                {column.lookup.as_of_input.split(".").pop()}
                              </span>
                            </>
                          )}
                        </span>
                      )}
                      {column.scd_type_override != null && (
                        <span>SCD {column.scd_type_override}</span>
                      )}
                      {column.is_system && <span>DAWAM</span>}
                      {!column.additivity &&
                        !column.references_table_id &&
                        column.scd_type_override == null &&
                        !column.is_system && <span className="text-subtle-foreground">—</span>}
                    </div>
                  </TableCell>
                  <TableCell className="min-w-48 whitespace-normal text-muted-foreground">
                    {column.description || "—"}
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      </Section>

      {indexed && (
        <Section title="Indexes" empty={(table.indexes ?? []).length === 0}>
          <Table aria-label="Indexes">
            <TableHeader>
              <TableRow>
                <TableHead>Name</TableHead>
                <TableHead>Columns</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {(table.indexes ?? []).map((index) => (
                <TableRow key={index.id}>
                  <TableCell mono>{index.name}</TableCell>
                  <TableCell mono className="text-muted-foreground">
                    ({index.columns.map((c) => c.name).join(", ")})
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </Section>
      )}

      <Section title="Relationships" empty={out.length + incoming.length === 0}>

        <Table aria-label="Table relationships">
          <TableHeader>
            <TableRow>
              <TableHead>Cardinality</TableHead>
              <TableHead>Column</TableHead>
              <TableHead>Table</TableHead>
              <TableHead>Role</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {out.map((c) => (
              <TableRow key={`out:${c.id}`}>
                <TableCell>many → one</TableCell>
                <TableCell mono>{c.name}</TableCell>
                <TableCell>→ {link(c.references_table_id)}</TableCell>
                <TableCell mono>{c.role_name ?? <span className="font-sans">—</span>}</TableCell>
              </TableRow>
            ))}
            {incoming.map(({ from, column }) => (
              <TableRow key={`in:${column.id}`}>
                <TableCell>one ← many</TableCell>
                <TableCell mono>{column.name}</TableCell>
                <TableCell>← {link(from.id)}</TableCell>
                <TableCell mono>
                  {column.role_name ?? <span className="font-sans">—</span>}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </Section>
    </>
  );
}
