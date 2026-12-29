import type { Measure, PartitionType, Step } from "./PriceCell";

/** The words of a limit in every measure: the first one, the unit, and everything larger than the last limit. */
const LIMIT = {
  width: ["ширина до", "м", "шире"],
  side: ["большая сторона до", "м", "больше"],
  area: ["площадь до", "м²", "больше"],
} as const;

const MASTER = "цену называет мастер";
type Ladder = Pick<PartitionType, "measure" | "steps">;

export const number = (value: number) => value.toLocaleString("ru-RU", { maximumFractionDigits: 3 });

function sumWords({ per_item, per_sqm, sqm_included }: Pick<Step, "per_item" | "per_sqm" | "sqm_included">): string {
  const item = per_item ? `${number(per_item)} $ за изделие` : "";
  const rate = per_sqm ? `${number(per_sqm)} $ за ${sqm_included ? `каждый м² сверх ${number(sqm_included)} м²` : "м²"}` : "";
  return [item, rate].filter(Boolean).join(" и ") || MASTER;
}

const ordered = (steps: Step[]) => [...steps].sort((a, b) => (a.up_to ?? Infinity) - (b.up_to ?? Infinity));

/** The steps as the bot tells them to a client. The same words come from `src/engine/steps.py`. */
export function ladder({ measure, steps }: Ladder): { size: string; sum: string }[] {
  const limited = ordered(steps).filter((step) => step.up_to != null);
  const rest = steps.find((step) => step.up_to == null);
  const last = rest ? sumWords(rest) : MASTER;
  if (measure === "none" || !limited.length) return [{ size: "", sum: last }];
  const [first, unit, more] = LIMIT[measure];
  return [
    ...limited.map((step, i) => ({ size: `${i ? "до" : first} ${number(step.up_to!)} ${unit}`, sum: sumWords(step) })),
    { size: more, sum: last },
  ];
}

export const words = (type: Ladder) => ladder(type).map(({ size, sum }) => (size ? `${size}: ${sum}` : sum)).join("; ");

/** What a step costs just at a limit. Null: it depends on the height too, so it cannot be compared. */
function costAt(step: Step, limit: number, measure: Measure): number | null {
  if (measure !== "area" && step.per_sqm) return null;
  return Math.round(((step.per_item ?? 0) + (step.per_sqm ?? 0) * Math.max(0, limit - step.sqm_included)) * 100) / 100;
}

/** A larger partition that costs less is nearly always a slip of the pen. */
export function cheaper({ measure, steps }: Ladder): string {
  const sorted = ordered(steps);
  if (measure === "none") return "";
  for (const [i, next] of sorted.entries()) {
    const step = sorted[i - 1];
    if (!step || step.up_to == null) continue;
    const [now, then] = [costAt(step, step.up_to, measure), costAt(next, step.up_to, measure)];
    if (now && then && then < now) {
      const [, unit, more] = LIMIT[measure];
      return `До ${number(step.up_to)} ${unit} изделие стоит ${number(now)} $, а чуть ${more} уже ${number(then)} $. Проверьте, так ли задумано.`;
    }
  }
  return "";
}
