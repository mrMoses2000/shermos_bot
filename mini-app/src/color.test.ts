import { describe, expect, it } from "vitest";
import { colorToHex, hexOf, hexToColor, ralOf } from "./color";

describe("colour codes", () => {
  it.each(["RAL 7016", "ral7016", "РАЛ 7016", " 7016 ", "#373F43", "373f43"])("understands %s", (code) => {
    expect(hexOf(code)).toBe("#373f43");
  });

  it.each(["", "RAL", "7999", "#37", "#373F4", "синий", "#GGGGGG"])("knows no colour for «%s»", (code) => {
    expect(hexOf(code)).toBeUndefined();
  });

  it("names a RAL colour and leaves the others without a name", () => {
    expect(ralOf("#373f43")).toBe("RAL 7016");
    expect(ralOf("#373f44")).toBeUndefined();
  });

  it("goes to the numbers of the database and back", () => {
    expect(hexToColor("#ff0000", 0.35)).toEqual([1, 0, 0, 0.35]);
    expect(colorToHex([0.85, 0.95, 1, 0.24])).toBe("#d9f2ff");
  });
});
