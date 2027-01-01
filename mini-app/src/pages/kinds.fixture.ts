import type { Kinds, Measure } from "../components/PriceCell";

/** The answer of GET /api/pricing/kinds, shortened. */
const openings = [
  { id: "fixed", name: "Без двери" },
  { id: "sliding", name: "Раздвижная, любое число створок" },
  { id: "sliding_2", name: "Раздвижная, 2 створки" },
  { id: "sliding_4", name: "Раздвижная, 4 створки" },
  { id: "swing", name: "Распашная дверь" },
  { id: "other", name: "Другое" },
];
const all = openings.map((one) => one.id);
const wide: Measure[] = ["none", "width", "area"];
const cornered: Measure[] = ["none", "side", "area"];
const straight = { id: "straight", name: "Прямая", openings: all, measures: wide };
const niche = { id: "niche", name: "П-образная, три стены", openings: all, measures: ["none", "area"] as Measure[] };
const onWall = { id: "on_wall", name: "Створки едут вдоль стены", openings: ["sliding", "sliding_2", "other"], measures: wide };
const corner = { id: "corner", name: "Угловая, две стены", openings: all, measures: cornered };
const entry = { id: "corner_entry", name: "Угловая, двери сходятся в углу", openings: ["sliding", "other"], measures: cornered };

export const KINDS: Kinds = {
  framed: { name: "В профиле", openings, forms: [straight, corner, niche, onWall] },
  glass: { name: "Цельное стекло", openings, forms: [straight, corner, niche, onWall] },
  shower: { name: "Душевая", openings, forms: [straight, corner, entry, niche] },
  bath: { name: "На ванну", openings, forms: [straight, corner, entry] },
};
