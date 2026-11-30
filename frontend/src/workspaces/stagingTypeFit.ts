/**
 * Can a Staging type hold the source's values? Mirrors the backend's `staging_type_fit.py`
 * (the `types_hold_source` check, spec §6.11): change them together. `incompatible` is a
 * different family (the load would fail); `narrower` is the right family but too small.
 */
export type NeutralType = {
  type: string;
  length?: number | null;
  precision?: number | null;
  scale?: number | null;
};

export type Misfit = { kind: "incompatible" | "narrower"; message: string };

const INTEGER_RANK: Record<string, number> = {
  smallint: 1,
  integer: 2,
  bigint: 3,
};
const INTEGER_DIGITS: Record<string, number> = {
  smallint: 5,
  integer: 10,
  bigint: 19,
};
const APPROX = ["float", "double"];
const NUMBER = [...Object.keys(INTEGER_RANK), "decimal", ...APPROX];
const TEXT = ["char", "string", "text"];
const DATE_TIME = ["date", "time", "timestamp", "timestamptz"];
const LABELS: Record<string, string> = {
  string: "varchar",
  double: "double precision",
  float: "real",
};

export function typeLabel(t: NeutralType): string {
  const name = LABELS[t.type] ?? t.type;
  if (t.length && ["char", "string", "binary"].includes(t.type)) {
    return `${name}(${t.length})`;
  }
  if (t.type === "decimal" && t.precision != null) {
    return `${name}(${t.precision},${t.scale ?? 0})`;
  }
  return name;
}

/** Digits before and after the point of an integer or decimal type. */
function decimalShape(t: NeutralType): [number, number] | null {
  const digits = INTEGER_DIGITS[t.type];
  if (digits !== undefined) {
    return [digits, 0];
  }
  if (t.type === "decimal" && t.precision != null) {
    const scale = t.scale ?? 0;
    return [t.precision - scale, scale];
  }
  return null;
}

function fitsNumber(source: NeutralType, target: NeutralType): boolean {
  if (APPROX.includes(target.type)) {
    return source.type !== "double" || target.type === "double";
  }
  if (APPROX.includes(source.type)) {
    return false;
  }
  const s = decimalShape(source);
  const t = decimalShape(target);
  if (!s || !t) {
    return true;
  }
  if (source.type in INTEGER_RANK && target.type in INTEGER_RANK) {
    return (INTEGER_RANK[target.type] ?? 0) >= (INTEGER_RANK[source.type] ?? 0);
  }
  return t[0] >= s[0] && t[1] >= s[1];
}

function fitsText(source: NeutralType, target: NeutralType): boolean {
  if (target.type === "text") {
    return true;
  }
  if (![...TEXT, "json"].includes(source.type)) {
    return true;
  }
  if (source.type === "text" || source.type === "json" || !source.length) {
    return !target.length && target.type !== "char";
  }
  return !target.length || target.length >= source.length;
}

function fitsTime(source: NeutralType, target: NeutralType): boolean {
  return (
    source.type === target.type ||
    (source.type === "date" && target.type === "timestamp") ||
    (source.type === "date" && target.type === "timestamptz") ||
    (source.type === "timestamp" && target.type === "timestamptz")
  );
}

function narrower(target: string, source: string): Misfit {
  const shorter =
    /^(varchar|char)/.test(target) && /^(varchar|char|text|json)/.test(source);
  return {
    kind: "narrower",
    message: shorter
      ? `${target} is shorter than the source's ${source}.`
      : `${target} is narrower than the source's ${source}.`,
  };
}

/** How `target` falls short of holding every `source` value; null when it holds them. */
export function misfit(
  source: NeutralType,
  target: NeutralType,
): Misfit | null {
  const s = source.type;
  const t = target.type;
  if (!s || !t) {
    return null;
  }
  const sLabel = typeLabel(source);
  const tLabel = typeLabel(target);
  const incompatible: Misfit = {
    kind: "incompatible",
    message: `${typeLabel({ type: t })} can't hold ${typeLabel({ type: s })} values from the source.`,
  };
  if (TEXT.includes(t)) {
    if (s === "binary") {
      return incompatible;
    }
    return fitsText(source, target) ? null : narrower(tLabel, sLabel);
  }
  if (TEXT.includes(s)) {
    return incompatible;
  }
  if (
    (s === "boolean" && t in INTEGER_RANK) ||
    (s in INTEGER_RANK && t === "boolean")
  ) {
    return narrower(tLabel, sLabel);
  }
  if (NUMBER.includes(s)) {
    if (!NUMBER.includes(t)) {
      return incompatible;
    }
    return fitsNumber(source, target) ? null : narrower(tLabel, sLabel);
  }
  if (DATE_TIME.includes(s)) {
    if (!DATE_TIME.includes(t)) {
      return incompatible;
    }
    if (fitsTime(source, target)) {
      return null;
    }
    const dated = ["date", "timestamp", "timestamptz"];
    return dated.includes(s) && dated.includes(t)
      ? narrower(tLabel, sLabel)
      : incompatible;
  }
  if (s === "binary" && t === "binary") {
    return target.length && (!source.length || target.length < source.length)
      ? narrower(tLabel, sLabel)
      : null;
  }
  if (s === t) {
    return null;
  }
  return ["boolean", "uuid", "json", "binary"].includes(s)
    ? incompatible
    : null;
}
