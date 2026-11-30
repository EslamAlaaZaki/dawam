import { describe, expect, it } from "vitest";

import { misfit, type NeutralType } from "./stagingTypeFit";

const t = (
  type: string,
  length?: number,
  precision?: number,
  scale?: number,
): NeutralType => ({ type, length, precision, scale });

describe("misfit", () => {
  it.each([
    [t("integer"), t("integer")],
    [t("smallint"), t("bigint")],
    [t("integer"), t("decimal", undefined, 12, 0)],
    [t("integer"), t("double")],
    [t("decimal", undefined, 10, 2), t("decimal", undefined, 12, 2)],
    [t("string", 50), t("string", 200)],
    [t("string", 50), t("text")],
    [t("integer"), t("string", 20)],
    [t("date"), t("timestamp")],
    [t("timestamp"), t("timestamptz")],
    [t("uuid"), t("text")],
    [t("mystery"), t("integer")],
  ])("holds %j in %j", (source, target) => {
    expect(misfit(source, target)).toBeNull();
  });

  it.each([
    [
      t("timestamp"),
      t("integer"),
      "integer can't hold timestamp values from the source.",
    ],
    [
      t("integer"),
      t("timestamp"),
      "timestamp can't hold integer values from the source.",
    ],
    [t("string", 20), t("integer"), "integer can't hold varchar values"],
    [t("date"), t("time"), "time can't hold date values"],
    [t("binary"), t("text"), "text can't hold binary values"],
  ])("a different family: %j into %j", (source, target, message) => {
    const found = misfit(source, target);
    expect(found?.kind).toBe("incompatible");
    expect(found?.message).toContain(message);
  });

  it.each([
    [
      t("string", 200),
      t("string", 50),
      "varchar(50) is shorter than the source's varchar(200)",
    ],
    [
      t("text"),
      t("string", 255),
      "varchar(255) is shorter than the source's text",
    ],
    [
      t("integer"),
      t("boolean"),
      "boolean is narrower than the source's integer",
    ],
    [
      t("boolean"),
      t("integer"),
      "integer is narrower than the source's boolean",
    ],
    [t("bigint"), t("integer"), "integer is narrower than the source's bigint"],
    [
      t("decimal", undefined, 12, 2),
      t("decimal", undefined, 10, 2),
      "decimal(10,2) is narrower than the source's decimal(12,2)",
    ],
    [t("decimal", undefined, 10, 2), t("integer"), "integer is narrower"],
    [t("double"), t("float"), "narrower"],
    [t("timestamp"), t("date"), "date is narrower than the source's timestamp"],
    [t("binary", 32), t("binary", 16), "narrower"],
  ])(
    "the right family but too small: %j into %j",
    (source, target, message) => {
      const found = misfit(source, target);
      expect(found?.kind).toBe("narrower");
      expect(found?.message).toContain(message);
    },
  );
});
