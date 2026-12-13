"use client";

import type { KnobInfo, SettingValue } from "../api/documentAi";
import { Input } from "../components/ui/input";
import { Switch } from "../components/ui/switch";
import { NativeSelect } from "./parts";

export const KNOB_GROUPS: { key: KnobInfo["group"]; title: string }[] = [
  { key: "chunking", title: "Chunking" },
  { key: "indexing", title: "Indexing" },
  { key: "retrieval", title: "Retrieval" },
  { key: "reranking", title: "Reranking" },
];

/** A knob's value for reading: on/off, a choice, or a number. */
export function knobText(knob: KnobInfo, value: SettingValue | undefined) {
  if (value === undefined) {
    return "—";
  }
  if (knob.kind === "bool") {
    return value ? "On" : "Off";
  }
  return String(value);
}

/** A number input's text as the knob's value; an empty or invalid entry is kept as text so
 * the API reports it. */
export function parseNumber(text: string): SettingValue {
  const n = Number(text);
  return text.trim() === "" || Number.isNaN(n) ? text : n;
}

/** The control that edits one Document AI knob: a switch, a select or a number field.
 * Pass an id when the caller renders the label separately. */
export function KnobControl({
  knob,
  value,
  onChange,
  disabled = false,
  label = knob.label,
  id,
  descriptionId,
  min = knob.min,
  max = knob.max,
}: {
  knob: KnobInfo;
  value: SettingValue;
  onChange: (value: SettingValue) => void;
  disabled?: boolean;
  label?: string;
  id?: string;
  descriptionId?: string;
  min?: number | null;
  max?: number | null;
}) {
  const fieldProps = { id, disabled, "aria-describedby": descriptionId };

  if (knob.kind === "bool") {
    const control = (
      <Switch
        {...fieldProps}
        checked={value === true}
        onCheckedChange={onChange}
      />
    );
    return id ? control : (
      <label className="flex items-center gap-2 text-sm font-medium">
        {control}
        {label}
      </label>
    );
  }

  let control;
  if (knob.kind === "choice") {
    control = (
      <NativeSelect
        {...fieldProps}
        value={String(value)}
        className={id ? "h-8 w-auto max-w-full" : undefined}
        onChange={(e) => onChange(e.target.value)}
      >
        {knob.choices.map((c) => (
          <option key={c} value={c}>
            {c}
          </option>
        ))}
      </NativeSelect>
    );
  } else {
    control = (
      <Input
        {...fieldProps}
        type="number"
        inputMode={knob.kind === "int" ? "numeric" : "decimal"}
        step={knob.kind === "int" ? 1 : "any"}
        min={min ?? undefined}
        max={max ?? undefined}
        value={String(value)}
        onChange={(e) => onChange(parseNumber(e.target.value))}
        className={id ? "h-8 w-24 tabular-nums" : "max-w-40"}
      />
    );
  }
  return id ? control : (
    <label className="flex flex-col gap-1.5 text-sm font-medium">
      {label}
      {control}
    </label>
  );
}
