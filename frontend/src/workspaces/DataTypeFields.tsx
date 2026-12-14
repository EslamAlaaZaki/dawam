import { useId } from "react";

import { NEUTRAL_TYPES, type DwColumn } from "../api/dwModel";
import { FieldSelect } from "../components/ui/field-select";
import { Input } from "../components/ui/input";
import { labelClasses } from "./parts";

/** The types that take a length. */
export const LENGTH_TYPES = ["char", "string", "binary"];

type DataType = DwColumn["data_type"];

function whole(value: FormDataEntryValue | null): number | undefined {
  const text = String(value ?? "").trim();
  return text === "" ? undefined : Number(text);
}

/** The data type a form holds: `type` plus the length, precision and scale it takes. */
export function readDataType(data: FormData, type: string): DataType {
  const out: DataType = { type };
  if (LENGTH_TYPES.includes(type)) {
    out.length = whole(data.get("length"));
  }
  if (type === "decimal") {
    out.precision = whole(data.get("precision"));
    out.scale = whole(data.get("scale"));
  }
  return out;
}

/**
 * The Model editor's data type control: a type list, and the length (char, string, binary)
 * or the precision and scale (decimal) it takes. The caller owns the chosen `type`; the
 * numbers are read from the form with `readDataType`.
 */
export function DataTypeFields({
  type,
  onTypeChange,
  initial,
  disabled = false,
  inline = false,
}: {
  type: string;
  onTypeChange: (type: string) => void;
  /** The numbers the inputs start with. */
  initial?: DataType;
  disabled?: boolean;
  /** Lay the controls out in one row. */
  inline?: boolean;
}) {
  const id = useId();
  const types: readonly string[] = (
    NEUTRAL_TYPES as readonly string[]
  ).includes(type)
    ? NEUTRAL_TYPES
    : [type, ...NEUTRAL_TYPES];
  return (
    <div
      className={
        inline
          ? "grid grid-cols-4 gap-2 [&>:first-child]:col-span-2"
          : "contents"
      }
    >
      <div className={labelClasses}>
        <label htmlFor={id}>Data type</label>
        <FieldSelect
          id={id}
          name="data_type"
          value={type}
          disabled={disabled}
          onValueChange={onTypeChange}
          mono
          options={types.map((value) => ({ value, label: value }))}
        />
      </div>
      {LENGTH_TYPES.includes(type) && (
        <label className={labelClasses}>
          Length
          <Input
            name="length"
            type="number"
            min={1}
            disabled={disabled}
            defaultValue={initial?.length ?? undefined}
          />
        </label>
      )}
      {type === "decimal" && (
        <>
          <label className={labelClasses}>
            Precision
            <Input
              name="precision"
              type="number"
              min={1}
              max={38}
              disabled={disabled}
              defaultValue={initial?.precision ?? undefined}
            />
          </label>
          <label className={labelClasses}>
            Scale
            <Input
              name="scale"
              type="number"
              min={0}
              max={38}
              disabled={disabled}
              defaultValue={initial?.scale ?? undefined}
            />
          </label>
        </>
      )}
    </div>
  );
}
