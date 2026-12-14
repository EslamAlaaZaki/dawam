"use client";

import { useLayerModel } from "../api/dwDiagram";
import type { DwTable } from "../api/dwModel";
import { Badge } from "../components/ui/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { Loading } from "../shell/Loading";
import type { Reference } from "./ModelDialogs";
import { tableRelationships } from "./modelRelationships";
import { ROLES } from "./modelRoles";
import { EmptyState, ErrorText, h5Classes, linkButtonClasses, TableCard } from "./parts";
import { ColumnChips } from "./SchemaBrowser";

function SectionHeading({ title, count }: { title: string; count: number }) {
  return (
    <h6 className={h5Classes}>
      {title}{" "}
      <span className="font-normal text-subtle-foreground tabular-nums">{count}</span>
    </h6>
  );
}

/** Mounted by the Keys tab so the related tables' details are read only when needed. */
export function ModelTableKeys({
  workspaceId,
  table,
  onOpenTable,
}: {
  workspaceId: string;
  table: DwTable;
  onOpenTable: (target: Reference) => void;
}) {
  const model = useLayerModel(workspaceId, table.layer, table.id);
  const summaries = new Map(model.summaries.map((t) => [t.id, t]));
  const details = new Map([...model.tables, table].map((t) => [t.id, t]));
  const surrogate = table.columns.find((c) => c.role === "sk");
  const [natural, ...otherNatural] = table.columns.filter((c) => c.role === "nk");
  const foreign = table.columns.filter((c) => c.role === "fk");
  const keys = [
    ...(surrogate ? [{ column: surrogate, additionalColumns: [] }] : []),
    ...(natural ? [{ column: natural, additionalColumns: otherNatural }] : []),
    ...foreign.map((column) => ({ column, additionalColumns: [] })),
  ];
  const { out, incoming } = tableRelationships(table, model.tables);
  const relationships = [
    ...out.map((column) => ({ column, target: summaries.get(column.references_table_id ?? ""), outgoing: true })),
    ...incoming.map(({ column, from }) => ({ column, target: from, outgoing: false })),
  ];

  return (
    <>
      <section className="flex min-w-0 flex-col gap-2">
        <SectionHeading title="Keys" count={keys.length} />
        {keys.length === 0 ? (
          <EmptyState>No keys.</EmptyState>
        ) : (
          <TableCard>
            <Table aria-label="Keys">
              <TableHeader>
                <TableRow>
                  <TableHead className="w-1/5">Type</TableHead>
                  <TableHead className="w-1/3">Column</TableHead>
                  <TableHead>References</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {keys.map(({ column, additionalColumns }) => {
                  const [label, variant] = ROLES[column.role];
                  const targetId = column.role === "fk" ? column.references_table_id : null;
                  const target = targetId ? summaries.get(targetId) : undefined;
                  const targetKey = targetId ? details.get(targetId)?.columns.find((c) => c.role === "sk") : undefined;
                  return (
                    <TableRow key={column.id}>
                      <TableCell><Badge variant={variant}>{label}</Badge></TableCell>
                      <TableCell mono>
                        {additionalColumns.length > 0
                          ? <ColumnChips columns={[column, ...additionalColumns].map((c) => c.name)} />
                          : column.name}
                      </TableCell>
                      <TableCell mono>
                        {targetId && (
                          <>
                            <span className="text-subtle-foreground">→</span>{" "}
                            {target ? `${target.layer}.${target.name}` : <span className="font-sans">another table</span>}
                            {targetKey && <span className="text-muted-foreground"> ({targetKey.name})</span>}
                          </>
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
      <section className="flex min-w-0 flex-col gap-2">
        <SectionHeading title="Relationships" count={relationships.length} />
        {relationships.length > 0 && (
          <TableCard>
            <Table aria-label="Table relationships">
              <TableHeader>
                <TableRow>
                  <TableHead className="w-1/6">Cardinality</TableHead>
                  <TableHead className="w-1/3">Column</TableHead>
                  <TableHead className="w-1/3">Table</TableHead>
                  <TableHead>Role</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {relationships.map(({ column, target, outgoing }) => (
                  <TableRow key={`${outgoing ? "out" : "in"}:${column.id}`}>
                    <TableCell>{outgoing ? "many → one" : "one ← many"}</TableCell>
                    <TableCell mono>{column.name}</TableCell>
                    <TableCell>
                      {outgoing ? "→" : "←"}{" "}
                      {target ? (
                        <button type="button" className={`${linkButtonClasses} font-mono`} onClick={() => onOpenTable(target)}>
                          {target.layer}.{target.name}
                        </button>
                      ) : "another table"}
                    </TableCell>
                    <TableCell mono>{column.role_name ?? <span className="font-sans text-subtle-foreground">—</span>}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableCard>
        )}
        {model.isPending && <Loading className="p-0" />}
        {model.error && <ErrorText>Could not load all relationships: {model.error.message}</ErrorText>}
        {relationships.length === 0 && !model.isPending && !model.error && (
          <EmptyState>No relationships.</EmptyState>
        )}
      </section>
    </>
  );
}
