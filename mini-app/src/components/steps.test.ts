import { describe, expect, it } from "vitest";
import type { Step } from "./PriceCell";
import { cheaper, examplePrice, words } from "./steps";

const step = (up_to: number | null, per_item: number | null, per_sqm: number | null = null, sqm_included = 0): Step => ({ up_to, per_item, per_sqm, sqm_included });

describe("base price before saving", () => {
  it("uses inclusive, sorted limits and charges only the area above the allowance", () => {
    const steps = [step(null, 300, 120, 3), step(3, 300), step(2, null)];
    expect(examplePrice({ measure: "area", steps }, 2, 0)).toBeNull();
    expect(examplePrice({ measure: "area", steps }, 3, 0)?.total).toBe(300);
    expect(examplePrice({ measure: "area", steps }, 4.25, 0)).toEqual({
      total: 450, calculation: "300 $ + 1,25 м² × 120 $", included: 3,
    });
    expect(examplePrice({ measure: "area", steps: [] }, 4, 0)).toBeNull();
  });

  it("chooses by length but multiplies the rate by glass area", () => {
    const steps = [step(1.5, 200, 90, 3), step(null, null, 110)];
    for (const measure of ["side", "width"] as const) {
      expect(examplePrice({ measure, steps }, 2, 1.5)?.total).toBe(200);
      expect(examplePrice({ measure, steps }, 4, 1.5)?.total).toBe(290);
      expect(examplePrice({ measure, steps }, 4, 1.501)?.total).toBe(440);
    }
  });

  it("rounds the extra charge to cents like the bot before adding the fixed part", () => {
    const steps = [step(null, 1.01, 1)];
    expect(examplePrice({ measure: "none", steps }, 1.125, 0)?.total).toBe(2.13);
    expect(examplePrice({ measure: "none", steps }, 1.375, 0)?.total).toBe(2.39);
  });
});

describe("steps in words", () => {
  // The same rows and the same sentences as in tests/test_partition_types.py: the page and the bot must not differ.
  it("says them like the bot", () => {
    expect(words({ measure: "width", steps: [step(null, 300), step(1.6, 260), step(1.2, 250.5)] }))
      .toBe("ширина до 1,2 м: 250,5 $ за изделие; до 1,6 м: 260 $ за изделие; шире: 300 $ за изделие");
    expect(words({ measure: "side", steps: [step(1, 310)] })).toBe("большая сторона до 1 м: 310 $ за изделие; больше: цену называет мастер");
    expect(words({ measure: "area", steps: [step(3, 380), step(null, 380, 120, 3)] }))
      .toBe("площадь до 3 м²: 380 $ за изделие; больше: 380 $ за изделие и 120 $ за каждый м² сверх 3 м²");
    expect(words({ measure: "none", steps: [step(null, null, 150)] })).toBe("150 $ за м²");
    expect(words({ measure: "none", steps: [] })).toBe("цену называет мастер");
    expect(words({ measure: "area", steps: [step(2, null)] })).toBe("площадь до 2 м²: цену называет мастер; больше: цену называет мастер");
  });
});

describe("a larger one that is cheaper", () => {
  it("compares two steps where they meet", () => {
    expect(cheaper({ measure: "area", steps: [step(1, 160), step(1.5, 200), step(null, null, 100)] }))
      .toBe("До 1,5 м² изделие стоит 200 $, а чуть больше уже 150 $. Проверьте, так ли задумано.");
    expect(cheaper({ measure: "width", steps: [step(1.2, 250), step(1.6, 260)] })).toBe("");
    expect(cheaper({ measure: "area", steps: [step(3, 380), step(null, 380, 120, 3)] })).toBe("");
  });

  it("takes sums that meet for equal", () => {
    expect(cheaper({ measure: "area", steps: [step(2.2, null, 90), step(null, 198)] })).toBe("");
    expect(cheaper({ measure: "area", steps: [step(1.1, null, 90), step(null, 99, 90, 1.1)] })).toBe("");
  });

  it("says nothing where the master names a price, or the height decides", () => {
    expect(cheaper({ measure: "width", steps: [step(1.2, 250), step(1.6, null)] })).toBe("");
    expect(cheaper({ measure: "width", steps: [step(1.2, 250), step(null, null, 90)] })).toBe("");
    expect(cheaper({ measure: "none", steps: [step(null, 10)] })).toBe("");
  });
});
