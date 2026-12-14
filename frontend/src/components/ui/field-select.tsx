"use client";

import { useState, type AriaAttributes, type ComponentProps } from "react";

import { cn } from "../../lib/utils";
import { Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectTrigger, SelectValue } from "./select";

type Option = { value: string; label: string; disabled?: boolean };
type OptionGroup = { label: string; options: readonly Option[] };

export type FieldSelectProps = AriaAttributes &
  Pick<ComponentProps<typeof SelectTrigger>, "autoFocus" | "className" | "id" | "onKeyDown"> & {
    options: readonly (Option | OptionGroup)[];
    name?: string;
    value?: string;
    defaultValue?: string;
    onValueChange?: (value: string) => void;
    disabled?: boolean;
    required?: boolean;
    placeholder?: string;
    mono?: boolean;
  };

// Radix reserves the empty string for the placeholder, so an actual empty
// option needs a different value inside the styled control.
const EMPTY_OPTION = "__dawam_empty_option__";

export function FieldSelect({
  options,
  name,
  value,
  defaultValue,
  onValueChange,
  disabled,
  required,
  placeholder,
  mono,
  className,
  ...triggerProps
}: FieldSelectProps) {
  const [selection, setSelection] = useState(defaultValue ?? "");
  const items = options.flatMap((option) => "options" in option ? option.options : [option]);
  const hasEmptyOption = items.some((option) => option.value === "");
  const selected = value ?? selection;
  const current = items.some((option) => option.value === selected) || (selected === "" && placeholder !== undefined)
    ? selected
    : items.find((option) => !option.disabled)?.value ?? "";

  // Keep the exact FormData value when Radix's native select contains the sentinel.
  const ownFormValue = name !== undefined && hasEmptyOption;
  const font = mono ? "font-mono" : undefined;

  function renderItem(option: Option) {
    return (
      <SelectItem key={option.value} value={option.value || EMPTY_OPTION} disabled={option.disabled}>
        {option.label}
      </SelectItem>
    );
  }

  return (
    <Select
      name={ownFormValue ? undefined : name}
      value={current === "" && hasEmptyOption ? EMPTY_OPTION : current}
      onValueChange={(next) => {
        const decoded = next === EMPTY_OPTION ? "" : next;
        setSelection(decoded);
        onValueChange?.(decoded);
      }}
      disabled={disabled}
      required={required}
    >
      <SelectTrigger className={cn(font, className)} {...triggerProps}>
        <SelectValue placeholder={placeholder} />
      </SelectTrigger>
      <SelectContent className={font}>
        {options.map((option) => "options" in option ? (
          <SelectGroup key={option.label}>
            <SelectLabel>{option.label}</SelectLabel>
            {option.options.map(renderItem)}
          </SelectGroup>
        ) : renderItem(option))}
      </SelectContent>
      {ownFormValue && <input type="hidden" name={name} value={current} disabled={disabled} />}
    </Select>
  );
}
