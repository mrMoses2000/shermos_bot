/**
 * Smoke tests for the CMS pages — only Login was tested before, so any
 * regression in PricingEditor / Orders / etc. would have shipped
 * to Netlify silently. These render each page against a stubbed fetch and
 * assert the component (a) imports without throwing, (b) survives an empty
 * API response, (c) shows the expected fallback UI.
 *
 * No @testing-library/react — we drive React directly via react-dom/client
 * to keep the test deps minimal (we already have happy-dom + react + vitest).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import PricingEditor from "./PricingEditor";
import type { PartitionType, Step } from "../components/PriceCell";
import { KINDS } from "./kinds.fixture";

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => {
    root.unmount();
  });
  container.remove();
  vi.unstubAllGlobals();
});

const flushAsync = () => new Promise<void>((resolve) => setTimeout(resolve, 0));

const auth = { jwt: true } as const;
const price = (id: string, name: string, category: string, amount: number, metadata = {}, extra = {}) =>
  ({ id, name, category, amount, currency: "USD", updated_at: "2026-12-23T00:00:00Z", is_active: true, metadata, ...extra });
const step = (per_item: number | null, per_sqm: number | null, up_to: number | null = null, sqm_included = 0): Step => ({ up_to, per_item, per_sqm, sqm_included });
const kind = (id: string, name: string, look: PartitionType["look"], steps: Step[], extra: Partial<PartitionType> = {}): PartitionType =>
  ({ id, name, look, measure: "none", note: "", is_active: true, updated_at: "2026-12-29T00:00:00Z", steps, own: {}, ...extra });

const gray = price("glass_gray", "Серое, душевые и цельное стекло", "glass", 0, { scope: "frameless", unset: true }, { material_id: "glass_2" });
const service = price("service_1", "Монтаж", "service", 50, { unit: "order", mode: "always" });
const delivery = price("service_2", "Доставка", "service", 20, { unit: "order", mode: "ask" });
const discount = price("mod_volume_discount", "Скидка за объём", "discount", 6, { threshold_sqm: 8 }, { currency: "%" });
const swing = kind("rate_framed_swing", "Распашная дверь", { group: "framed", opening: "swing" }, []);
const alongWall = kind("type_1", "Вдоль стены", { group: "framed", opening: "sliding_2", form: "on_wall" }, [step(null, 175)]);
const oldList = kind("type_2", "Старый вид", { group: "shower", opening: "other" }, [step(210, null)]);
const shower = kind("type_3", "Прямая раздвижная", { group: "shower", opening: "sliding", form: "straight" },
  [step(240.5, null, 1.2), step(260, null, 1.6), step(300, null, 2)], { measure: "width", note: "стекло 8 мм", own: { addon_matting_band: 10 } });
const TYPES = [
  alongWall, swing, oldList, shower,
  kind("base_sliding2_standard", "Раздвижная, 2 створки", { group: "framed", opening: "sliding_2" }, [step(null, 150)]),
  kind("rate_glass_fixed", "Цельное стекло без двери", { group: "glass", opening: "fixed" }, [step(null, 120)], { is_active: false }),
];
const PRICES = [
  gray,
  price("glass_framed_2", "Серое, в профиле", "glass", 9, { scope: "framed" }, { material_id: "glass_2" }),
  price("frame_price_2", "Белый, профиль", "frame", 4, {}, { currency: "%", material_id: "frame_2" }),
  price("addon_matting_band", "Широкая матовая полоса", "addon", 12, { unit: "sqm" }),
  price("addon_complex_pattern", "Сложный рисунок вставок", "addon", 3, { unit: "sqm" }),
  price("addon_handle", "Дверная ручка", "addon", 80, { unit: "piece" }),
  price("project_framed", "Проекты: стационарная", "project", 140, { unit: "sqm" }),
  service, delivery, discount,
];
const MATERIALS = [
  { id: "glass_1", kind: "glass", name: "Прозрачное", look: "clear", color: [0.85, 0.95, 1, 0.24], is_active: true },
  { id: "glass_2", kind: "glass", name: "Серое", look: "clear", color: [0.2, 0.2, 0.201, 0.35], is_active: true },
  { id: "frame_1", kind: "frame", name: "Чёрный", look: "matte", color: [0.05, 0.05, 0.05, 1], is_active: true },
  { id: "frame_2", kind: "frame", name: "Белый", look: "gloss", color: [1, 1, 1, 1], is_active: false },
];
type Sent = { url: string; method: string; body: Record<string, unknown> };
const refuse = (detail: string, status = 422) => Response.json({ detail }, { status });

/** Opens the page on a stubbed server and returns the list of what is sent to it. */
async function open(answer: (request: Sent) => unknown = () => ({}), listed: (url: string) => unknown = () => undefined) {
  const sent: Sent[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method && init.method !== "GET") {
      const request = { url, method: init.method, body: JSON.parse(String(init.body)) };
      sent.push(request);
      const made = await answer(request);
      return made instanceof Response ? made : Response.json(made);
    }
    const own = listed(url);
    if (own instanceof Response) return own;
    return Response.json(own ?? (url.includes("/kinds") ? KINDS
      : { items: url.includes("/types") ? TYPES : url.includes("/prices") ? PRICES : url.includes("/materials") ? MATERIALS : [] }));
  }));
  await act(async () => { root.render(<PricingEditor initData={auth} />); await flushAsync(); });
  return sent;
}

const all = <T extends HTMLElement>(selector: string, from: HTMLElement = container) => [...from.querySelectorAll<T>(selector)];
const section = (title: string) => all(".pricing-section").find((one) => one.querySelector("h3")?.textContent === title)!;
const row = (name: string) => all(".price-row").find((one) => one.querySelector("strong")?.textContent === name)!;
const tile = (name: string) => all(".material-tile").find((one) => one.querySelector("h4")?.textContent === name)!;
const button = (text: string, from: HTMLElement) => all<HTMLButtonElement>("button", from).find((one) => one.textContent === text)!;
/** The form behind a summary like "Добавить вид". */
const formOf = (summary: string, from: HTMLElement) =>
  all("summary", from).find((one) => one.textContent === summary)!.parentElement!.querySelector("form")!;
const click = (target: HTMLElement) => act(async () => { target.click(); await flushAsync(); });
const submit = (form: HTMLFormElement) => act(async () => {
  form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
  await flushAsync();
});
const fill = (form: HTMLElement, values: Record<string, string>) => act(async () => {
  for (const [name, value] of Object.entries(values)) {
    const field = form.querySelector<HTMLInputElement | HTMLSelectElement>(`[name="${name}"]`)!;
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), "value")!.set!.call(field, value);
    field.dispatchEvent(new Event(field instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
    await flushAsync();
  }
});
const choices = (form: HTMLElement, name: string) => all("option", form.querySelector<HTMLElement>(`[name="${name}"]`)!).map((one) => one.textContent);
const answer = (from: HTMLElement) => from.querySelector('[role="alert"], [role="status"]')?.textContent;

describe("prices: loading", () => {
  it("says that nothing came and asks again, instead of an empty list", async () => {
    let broken = true;
    await open(undefined, () => (broken ? refuse("x", 500) : undefined));
    expect(container.textContent).toContain("Не удалось загрузить");
    expect(container.querySelector(".pricing-section")).toBeNull();
    broken = false;
    await click(button("Повторить", container));
    expect(container.textContent).not.toContain("Не удалось загрузить");
    expect(row("Распашная дверь")).toBeDefined();
  });

  it("shows the page also when the price list is empty, so that rows can be added", async () => {
    await open(undefined, (url) => (/prices|types/.test(url) ? { items: [] } : undefined));
    expect(all("summary").filter((one) => one.textContent === "Добавить изделие")).toHaveLength(4);
  });
});

describe("prices: types of partitions", () => {
  const editor = async (name: string) => {
    await click(all<HTMLButtonElement>("button", row(name)).find((one) => one.getAttribute("aria-label") === `Изменить: ${name}`)!);
    return row(name).querySelector<HTMLFormElement>(".type-form")!;
  };
  const type = (field: HTMLInputElement, value: string) => act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, value);
    field.dispatchEvent(new Event("input", { bubbles: true }));
  });
  const cell = (form: HTMLElement, label: string) => form.querySelector<HTMLInputElement>(`input[aria-label="${label}"]`)!;
  const said = (form: HTMLElement) => form.querySelector(".type-words")!.textContent!;

  it("adds area prices directly to a four-leaf partition and previews the unsaved rates", async () => {
    const four = kind("base_sliding4_standard", "Раздвижная, 4 створки", { group: "framed", opening: "sliding_4" }, [step(null, 115)]);
    const sent = await open(({ body }) => ({ ...four, ...body }), (url) => url.includes("/types") ? { items: [four] } : undefined);
    const form = await editor(four.name);
    const total = () => form.querySelector(".example-total strong")!.textContent;
    expect(total()).toBe("460 $");
    await click(button("Добавить размер", form));
    expect(form.querySelector<HTMLSelectElement>('[name="measure"]')!.value).toBe("area");
    expect(cell(form, "За м², $, больше последнего размера").value).toBe("115");
    await type(cell(form, "Площадь до, м², ступень 1"), "3");
    await type(cell(form, "За изделие, $, ступень 1"), "320");
    await type(cell(form, "За изделие, $, больше последнего размера"), "320");
    await type(cell(form, "Сколько м² входит, больше последнего размера"), "3");
    expect(total()).toBe("435 $");
    await type(form.querySelector<HTMLInputElement>(".example-inputs input")!, "2,5");
    expect(total()).toBe("320 $");
    expect(sent).toHaveLength(0);
    await submit(form);
    expect(sent[0].body).toMatchObject({ opening: "sliding_4", measure: "area", form: null,
      steps: [step(320, null, 3), step(320, 115, null, 3)] });
  });

  it("shows the size button in every group and ignores a blank size when saving a single rate", async () => {
    const sent = await open(() => alongWall);
    for (const title of ["Перегородки в профиле", "Цельное стекло", "Душевые", "Душевые на ванну"]) {
      const form = formOf("Добавить изделие", section(title));
      await click(button("Добавить размер", form));
      expect(cell(form, "Площадь до, м², ступень 1")).not.toBeNull();
    }
    const form = await editor("Вдоль стены");
    await click(button("Добавить размер", form));
    await submit(form);
    expect(sent[0].body).toMatchObject({ measure: "none", steps: alongWall.steps });
  });

  it("keeps hidden widths and refuses to silently drop them on a change of form", async () => {
    const sent = await open(() => shower);
    const form = await editor(shower.name);
    await fill(form, { measure: "none" });
    await click(button("Добавить размер", form));
    expect(cell(form, "Ширина до, м, ступень 1").value).toBe("1,2");
    await fill(form, { form: "corner" });
    await submit(form);
    expect(answer(form)).toContain("верните прежнюю форму");
    expect(sent).toHaveLength(0);
    await fill(form, { form: "straight" });
    await submit(form);
    expect(sent[0].body).toMatchObject({ measure: "width", steps: [...shower.steps, step(null, null)] });
  });

  it("blocks duplicate boundaries and permits removing the last one", async () => {
    const sent = await open(() => alongWall);
    const form = await editor(alongWall.name);
    for (const i of [1, 2]) {
      await click(button("Добавить размер", form));
      await type(cell(form, `Площадь до, м², ступень ${i}`), "2");
    }
    await submit(form);
    expect(answer(form)).toContain("одинаковых размера");
    expect(sent).toHaveLength(0);
    for (const i of [2, 1]) await click(form.querySelector<HTMLElement>(`[aria-label="Убрать ступень ${i}"]`)!);
    expect(cell(form, "За м², $").value).toBe("175");
    await submit(form);
    expect(sent[0].body).toMatchObject({ measure: "none", steps: alongWall.steps });
  });

  it("puts every type into its group and shows its prices step by step", async () => {
    await open();
    const names = (title: string) => all(".price-row strong", section(title)).map((one) => one.textContent);
    expect(names("Перегородки в профиле")).toEqual(["Вдоль стены", "Раздвижная, 2 створки", "Распашная дверь"]);
    expect(names("Душевые")).toEqual(["Прямая раздвижная", "Старый вид"]);
    expect(all(".type-ladder li", row("Прямая раздвижная")).map((one) => one.textContent)).toEqual([
      "ширина до 1,2 м240,5 $ за изделие", "до 1,6 м260 $ за изделие", "до 2 м300 $ за изделие", "ширецену называет мастер"]);
    expect(row("Прямая раздвижная").textContent).toContain("Раздвижная, любое число створок · Прямая · стекло 8 мм · свои доплаты");
    expect(row("Вдоль стены").textContent).toContain("175 $ за м²");
    expect(row("Распашная дверь").textContent).toContain("цену называет мастер");
    expect(row("Старый вид").textContent).toContain("Укажите, как открывается");
    expect(container.textContent).toContain("бот берёт самое точное");
  });

  it("adds a type with steps by size, a price per square metre and a surcharge of its own", async () => {
    const made = kind("type_9", "Угловая", { group: "shower", opening: "sliding", form: "corner_entry" }, [step(310, null, 1), step(350, null)], { measure: "side" });
    const sent = await open(() => made);
    const form = () => formOf("Добавить изделие", section("Душевые"));
    await fill(form(), { name: "Угловая", opening: "swing" });
    expect(choices(form(), "form")).toEqual(["Любая", "Прямая", "Угловая, две стены", "П-образная, три стены"]);
    expect(choices(form(), "measure")).toEqual(["Одна цена для любого размера", "По площади стекла"]);
    await fill(form(), { opening: "sliding", form: "corner_entry", note: "стекло 8 мм" });
    expect(choices(form(), "measure")).toEqual(["Одна цена для любого размера", "По большей стороне угла", "По площади стекла"]);
    await fill(form(), { measure: "side" });
    await type(cell(form(), "Сторона до, м, ступень 1"), "1,2");
    await type(cell(form(), "За изделие, $, ступень 1"), "310,5");
    await type(cell(form(), "За изделие, $, больше последнего размера"), "350");
    expect(form().querySelector('[name="sqm_included"]')).toBeNull();
    await type(cell(form(), "За м², $, больше последнего размера"), "90");
    await type(cell(form(), "Сколько м² входит, больше последнего размера"), "4");
    expect(said(form())).toContain("большая сторона до 1,2 м: 310,5 $ за изделие; больше: 350 $ за изделие и 90 $ за каждый м² сверх 4 м²");
    await fill(form(), { "own:addon_matting_band": "0" });
    await submit(form());
    expect(sent).toEqual([{ url: expect.stringMatching(/\/api\/pricing\/types$/), method: "POST", body: {
      name: "Угловая", group: "shower", opening: "sliding", form: "corner_entry", measure: "side", note: "стекло 8 мм",
      steps: [step(310.5, null, 1.2), step(350, 90, null, 4)], own: { addon_matting_band: 0 } } }]);
    expect(row("Угловая").textContent).toContain("большая сторона до 1 м310 $ за изделие");
    expect(section("Душевые").textContent).toContain("«Угловая» теперь в прайсе");
    expect(form().querySelector<HTMLInputElement>('[name="name"]')!.value).toBe("");
  });

  it("leaves the price to the master when no sum is typed", async () => {
    const sent = await open(() => swing);
    const form = formOf("Добавить изделие", section("Цельное стекло"));
    await fill(form, { name: "Офисная", opening: "swing" });
    expect(said(form)).toContain("цену называет мастер");
    await submit(form);
    expect(sent[0].body).toMatchObject({ measure: "none", form: null, steps: [step(null, null)] });
  });

  it("changes one price, adds a size and removes one, with the version that is on the screen", async () => {
    const sent = await open(({ body }) => ({ ...shower, ...body, look: shower.look, updated_at: "2026-12-30T00:00:00Z" }));
    const form = await editor("Прямая раздвижная");
    expect(all(".step-row[role=group]", form)).toHaveLength(4);
    await type(cell(form, "За изделие, $, ступень 2"), "270");
    await click(button("Добавить размер", form));
    await type(cell(form, "Ширина до, м, ступень 4"), "2,5");
    await type(cell(form, "За изделие, $, ступень 4"), "320");
    await click(form.querySelector<HTMLElement>('[aria-label="Убрать ступень 1"]')!);
    expect(said(form)).toContain("ширина до 1,6 м: 270 $ за изделие; до 2 м: 300 $ за изделие; до 2,5 м: 320 $ за изделие; шире: цену называет мастер");
    await submit(form);
    expect(sent[0]).toMatchObject({ method: "PUT", url: expect.stringContaining("/api/pricing/types/type_3"), body: {
      name: "Прямая раздвижная", opening: "sliding", form: "straight", measure: "width", expected_version: shower.updated_at,
      steps: [step(270, null, 1.6), step(300, null, 2), step(320, null, 2.5), step(null, null)], own: { addon_matting_band: 10 } } });
    expect(row("Прямая раздвижная").querySelector(".type-form")).toBeNull();
    expect(answer(row("Прямая раздвижная"))).toBe("Сохранено. Бот уже считает по этой цене.");
    expect(row("Прямая раздвижная").textContent).toContain("до 2,5 м320 $ за изделие");
  });

  it("warns when a larger one is cheaper, but lets the owner save it", async () => {
    const sent = await open(() => shower);
    const form = await editor("Прямая раздвижная");
    expect(form.querySelector(".inline-draft-hint")).toBeNull();
    await type(cell(form, "За изделие, $, ступень 3"), "200");
    expect(said(form)).toContain("До 1,6 м изделие стоит 260 $, а чуть шире уже 200 $.");
    await submit(form);
    expect(sent).toHaveLength(1);
  });

  it("does not send what is no number, or a sum without its size", async () => {
    const sent = await open(() => shower);
    const form = await editor("Прямая раздвижная");
    await type(cell(form, "За изделие, $, ступень 1"), "две сотни");
    await submit(form);
    expect(answer(form)).toBe("Введите число, например 1,2.");
    await type(cell(form, "За изделие, $, ступень 1"), "250");
    await type(cell(form, "Ширина до, м, ступень 1"), "");
    await submit(form);
    expect(answer(form)).toBe("Укажите, до какого размера действует ступень.");
    expect(sent).toHaveLength(0);
  });

  it("asks for the sizes again when metres become square metres, and keeps the sums", async () => {
    await open();
    const form = await editor("Прямая раздвижная");
    await fill(form, { measure: "area" });
    expect(cell(form, "Площадь до, м², ступень 1").value).toBe("");
    expect(cell(form, "За изделие, $, ступень 1").value).toBe("240,5");
    // A form without such a size falls back to one price.
    await fill(form, { measure: "none" });
    expect(form.querySelector('[aria-label="Убрать ступень 1"]')).toBeNull();
  });

  it("offers only the surcharges that can count for the group", async () => {
    await open();
    const names = (title: string) => all<HTMLInputElement>('input[name^="own:"]', section(title)).map((one) => one.name.slice(4));
    expect(names("Цельное стекло")).toEqual(["glass_gray", "addon_matting_band", "frame_price_2"]);
    expect(names("Перегородки в профиле")).toEqual(["glass_framed_2", "addon_matting_band", "addon_complex_pattern", "frame_price_2"]);
    const gray = section("Цельное стекло").querySelector<HTMLInputElement>('[name="own:glass_gray"]')!;
    expect(gray.placeholder).toBe("Общая: цену называет мастер");
  });

  it("keeps what was typed when another device was first, shows its prices, and then saves", async () => {
    let now = shower;
    const sent = await open(({ body }) => (body.expected_version === now.updated_at ? { ...now, ...body, look: now.look }
      : refuse("Изделие уже изменили на другом устройстве. Проверьте новые цены и повторите.", 409)),
    (url) => (url.includes("/types") ? { items: TYPES.map((one) => (one.id === now.id ? now : one)) } : undefined));
    const form = await editor("Прямая раздвижная");
    await type(cell(form, "За изделие, $, ступень 1"), "255");
    now = { ...shower, steps: [step(240, null, 1.2)], updated_at: "2026-12-30T00:00:00Z" };
    await submit(form);
    await act(flushAsync);
    expect(all('[role="alert"]', row("Прямая раздвижная")).pop()!.textContent).toContain("уже изменили на другом устройстве");
    expect(row("Прямая раздвижная").querySelector(".type-ladder")!.textContent).toContain("240 $");
    expect(cell(form, "За изделие, $, ступень 1").value).toBe("255");
    await submit(form);
    expect(sent[1].body.expected_version).toBe("2026-12-30T00:00:00Z");
    expect(row("Прямая раздвижная").querySelector(".type-ladder")!.textContent).toContain("255 $");
  });

  it("takes over what another device has saved, except for what was typed here", async () => {
    let now = shower;
    const sent = await open(({ body }) => (body.expected_version === now.updated_at ? { ...now, ...body, look: now.look } : refuse("Изделие уже изменили.", 409)),
      (url) => (url.includes("/types") ? { items: TYPES.map((one) => (one.id === now.id ? now : one)) } : undefined));
    const form = await editor("Прямая раздвижная");
    await fill(form, { note: "стекло 10 мм" });
    now = { ...shower, steps: [step(240, null, 1.2)], own: { addon_matting_band: 5, frame_price_2: 3 }, updated_at: "2026-12-30T00:00:00Z" };
    await submit(form);
    await act(flushAsync);
    expect(cell(form, "За изделие, $, ступень 1").value).toBe("240");
    await submit(form);
    expect(sent[1].body).toMatchObject({ note: "стекло 10 мм", steps: [step(240, null, 1.2), step(null, null)], own: { addon_matting_band: 5, frame_price_2: 3 } });
  });

  it("says which number cannot be saved, instead of blaming the internet", async () => {
    const sent = await open(() => shower);
    const form = await editor("Прямая раздвижная");
    for (const [label, wrong, right, words] of [
      ["За изделие, $, ступень 1", "150,555", "150", "В сумме может быть не больше двух знаков после запятой."],
      ["За изделие, $, ступень 1", "10000000", "150", "Сумма слишком большая. Проверьте, нет ли лишних нулей."],
      ["Ширина до, м, ступень 1", "1,2345", "1,2", "В размере может быть не больше трёх знаков после запятой."],
    ]) {
      await type(cell(form, label), wrong);
      await submit(form);
      expect(answer(form)).toBe(words);
      await type(cell(form, label), right);
    }
    await type(cell(form, "За м², $, ступень 1"), "20");
    await type(cell(form, "Сколько м² входит, ступень 1"), "120");
    await submit(form);
    expect(answer(form)).toBe("В цену изделия может входить не больше 100 м².");
    await type(cell(form, "Сколько м² входит, ступень 1"), "");
    await fill(form, { "own:addon_matting_band": "12,345" });
    await submit(form);
    expect(answer(form)).toBe("В сумме может быть не больше двух знаков после запятой.");
    expect(sent).toHaveLength(0);
  });

  it("keeps what was typed when another type is opened", async () => {
    await open();
    const form = await editor("Прямая раздвижная");
    await type(cell(form, "За изделие, $, ступень 1"), "777");
    await editor("Старый вид");
    expect(cell(row("Прямая раздвижная"), "За изделие, $, ступень 1").value).toBe("777");
  });

  it("does not say that the bot counts when the price was removed", async () => {
    await open(({ body }) => ({ ...alongWall, ...body, look: alongWall.look }));
    const form = await editor("Вдоль стены");
    await type(cell(form, "За м², $"), "");
    await submit(form);
    expect(answer(row("Вдоль стены"))).toBe("Сохранено.");
  });

  it("shows the sentence of the server beside the form", async () => {
    await open(() => refuse("«Угловая» уже есть в списке.", 409));
    const form = formOf("Добавить изделие", section("Душевые"));
    await fill(form, { name: "угловая", opening: "swing" });
    await submit(form);
    await act(flushAsync);
    expect(answer(form.parentElement!)).toBe("«Угловая» уже есть в списке.");
    expect(form.querySelector<HTMLInputElement>('[name="name"]')!.value).toBe("угловая");
  });

  it("switches a type off and back on, and keeps it on the page", async () => {
    const sent = await open(({ body }) => ({ ...swing, is_active: body.is_active }));
    expect(all(".price-off .price-row strong", section("Цельное стекло")).map((one) => one.textContent)).toEqual(["Цельное стекло без двери"]);
    await click(button("Убрать", row("Распашная дверь")));
    expect(sent[0]).toMatchObject({ method: "POST", url: expect.stringContaining("/api/pricing/types/rate_framed_swing/active"), body: { is_active: false } });
    expect(row("Распашная дверь").closest(".price-off")).not.toBeNull();
    await click(button("Вернуть", row("Распашная дверь")));
    expect(sent[1].body).toEqual({ is_active: true });
    expect(row("Распашная дверь").closest(".price-off")).toBeNull();
  });
});

describe("prices: matting, design projects, discount", () => {
  it("keeps matting and the pattern in one block that can be switched off", async () => {
    const sent = await open(({ body }) => ({ ...PRICES[4], ...body }));
    expect(all(".price-row strong", section("Матировка и рисунок")).map((one) => one.textContent))
      .toEqual(["Широкая матовая полоса", "Сложный рисунок вставок"]);
    expect(section("Услуги и фурнитура").textContent).not.toMatch(/матовая|рисунок/);
    await click(button("Убрать", row("Сложный рисунок вставок")));
    expect(sent[0].url).toContain("/api/pricing/prices/addon_complex_pattern/active");
    expect(row("Сложный рисунок вставок").closest(".price-off")).not.toBeNull();
  });

  it("says that rates of design projects are not used in the chat", async () => {
    await open();
    expect(section("Проекты дизайнеров").textContent).toContain("В переписке с клиентами бот их не использует");
    expect(row("Стационарная").querySelector(".price-switch")).toBeNull();
  });

  it("changes the percent of the discount and the area where it begins", async () => {
    const sent = await open(({ body }) => ({ ...discount, metadata: { threshold_sqm: body.threshold_sqm ?? 8 } }));
    const area = row("Действует, когда площадь больше");
    expect(row("Скидка за объём").textContent).toContain("6 %");
    await click(area.querySelector<HTMLElement>(".inline-edit-button")!);
    const field = () => area.querySelector<HTMLInputElement>(".inline-number-input")!;
    const type = (value: string) => act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field(), value);
      field().dispatchEvent(new Event("input", { bubbles: true }));
    });
    await type("0");
    await submit(field().form!);
    expect(area.textContent).toContain("Введите площадь больше 0.");
    await type("12");
    await submit(field().form!);
    expect(sent).toHaveLength(1);
    expect(sent[0].body).toEqual({ threshold_sqm: 12, expected_version: discount.updated_at });
    expect(area.textContent).toContain("12 м²");
  });
});

describe("prices: one cell", () => {
  const edit = async (name: string, value?: string) => {
    await click(row(name).querySelector<HTMLElement>(".inline-edit-button")!);
    const field = row(name).querySelector<HTMLInputElement>(".inline-number-input")!;
    if (value !== undefined) {
      await act(async () => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, value);
        field.dispatchEvent(new Event("input", { bubbles: true }));
      });
    }
    return field;
  };

  it("leaves the price of glass to the master again, and only of glass", async () => {
    const sent = await open(() => ({ ...PRICES[1], amount: 0, metadata: { scope: "framed", unset: true } }));
    await edit("Дверная ручка");
    expect(button("Цену назовёт мастер", row("Дверная ручка"))).toBeUndefined();
    await click(tile("Серое").querySelector<HTMLElement>('[aria-label="Серое, в профиле 9 $/м²"]')!);
    await click(button("Цену назовёт мастер", tile("Серое")));
    expect(sent[0].body).toEqual({ unset: true, expected_version: PRICES[1].updated_at });
    expect(tile("Серое").textContent).toContain("В перегородках с профилемУказать цену");
  });

  it("shows the sentence of the server", async () => {
    await open(() => refuse("Укажите не более двух знаков после запятой."));
    await submit((await edit("Широкая матовая полоса", "10.123")).form!);
    expect(answer(row("Широкая матовая полоса"))).toBe("Укажите не более двух знаков после запятой.");
  });

  it("shows the new price beside the draft after somebody else has changed it, and then saves over it", async () => {
    const band = PRICES[3];
    let now = band;
    const sent = await open(({ body }) => {
      if (body.expected_version === now.updated_at) return { ...now, amount: body.amount };
      return refuse("Цена уже изменилась. Обновите прайс.", 409);
    }, (url) => (url.includes("/prices") ? { items: PRICES.map((one) => (one.id === now.id ? now : one)) } : undefined));
    const field = await edit("Широкая матовая полоса", "18");
    now = { ...band, amount: 19, updated_at: "2026-12-24T00:00:00Z" };
    await submit(field.form!);
    await act(flushAsync);
    expect(row("Широкая матовая полоса").textContent).toContain("Сейчас в прайсе: 19 $/м²");
    expect(field.value).toBe("18");
    await submit(field.form!);
    expect(sent[1].body).toEqual({ amount: 18, expected_version: "2026-12-24T00:00:00Z" });
    expect(row("Широкая матовая полоса").textContent).toContain("18 $/м²");
  });
});

describe("prices: glass and profile", () => {
  it("shows every material together with its prices and saves zero as a price", async () => {
    const sent = await open(() => ({ ...gray, metadata: { scope: "frameless" } }));
    expect(tile("Прозрачное").textContent).toContain("Входит в цену изделия");
    expect(tile("Серое").textContent).toContain("В перегородках с профилем9 $/м²");
    expect(tile("Серое").textContent).toContain("В душевых и цельном стеклеУказать цену");
    expect(tile("Белый").textContent).toContain("Нет в продаже");
    expect(tile("Белый").textContent).toContain("Наценка4 %");
    expect(tile("Белый").textContent).toContain("Глянцевый");
    expect(section("Стекло").textContent).toContain("и для распашных");
    expect(section("Стекло").textContent).toContain("«Матировка и рисунок»");

    await click(container.querySelector<HTMLElement>('[aria-label="Серое, душевые и цельное стекло: указать цену"]')!);
    const field = container.querySelector<HTMLInputElement>(".inline-price input")!;
    expect(field.value).toBe("");
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, "0");
      field.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await submit(field.form!);
    expect(sent).toHaveLength(1);
    expect(sent[0].url).toContain("/api/pricing/prices/glass_gray");
    expect(sent[0].body).toMatchObject({ amount: 0 });
  });

  it("adds glass by a colour code with its look and prices, an empty price stays unknown", async () => {
    const sent = await open(() => ({ id: "glass_ab", name: "Синее", _restored: false }));
    const form = formOf("Добавить стекло", section("Стекло"));
    expect(choices(form, "look")).toEqual(["Гладкое", "Рифлёное", "Матовое"]);
    await fill(form, { name: "Синее", code: "0000ff", look: "matte", framed: "15" });
    expect(form.querySelector<HTMLInputElement>('input[type="color"]')!.value).toBe("#0000ff");
    await submit(form);
    expect(sent[0].url).toContain("/api/pricing/materials");
    expect(sent[0].body).toEqual({ kind: "glass", name: "Синее", look: "matte", color: [0, 0, 1, 0.3], framed: 15, frameless: null });
    expect(section("Стекло").textContent).toContain("«Синее» в продаже");
  });

  it("asks for a colour instead of taking one by itself, and refuses a wrong code", async () => {
    const sent = await open(() => ({ id: "frame_ab", name: "Графит" }));
    const form = formOf("Добавить цвет профиля", section("Цвет профиля"));
    await fill(form, { name: "Графит" });
    await submit(form);
    expect(answer(form.parentElement!)).toContain("Выберите цвет");
    await fill(form, { code: "7999" });
    await submit(form);
    expect(answer(form.parentElement!)).toContain("Кода «7999» нет");
    expect(sent).toHaveLength(0);

    await fill(form, { code: "ral 7016" });
    expect(form.textContent).toContain("RAL 7016, #373F43");
    await submit(form);
    expect(sent[0].body).toEqual({ kind: "frame", name: "Графит", look: "matte", color: [55 / 255, 63 / 255, 67 / 255, 1], percent: null });
  });

  it("puts the colour of the picker into the text field", async () => {
    await open();
    const form = formOf("Добавить стекло", section("Стекло"));
    const picker = form.querySelector<HTMLInputElement>('input[type="color"]')!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(picker, "#373f43");
      picker.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(form.querySelector<HTMLInputElement>('[name="code"]')!.value).toBe("#373F43");
    expect(form.textContent).toContain("RAL 7016");
  });

  it("changes only what was edited: a colour that was only rounded is no change", async () => {
    const sent = await open();
    const form = formOf("Изменить", tile("Серое"));
    await submit(form);
    expect(sent).toHaveLength(0);
    expect(answer(tile("Серое"))).toBe("Ничего не изменилось.");
    await fill(form, { look: "fluted" });
    await submit(form);
    expect(sent[0]).toMatchObject({ method: "PATCH", url: expect.stringContaining("/api/pricing/materials/glass_2") });
    expect(sent[0].body).toEqual({ look: "fluted" });
  });

  it("changes the colour of glass and keeps its transparency", async () => {
    const sent = await open();
    const form = formOf("Изменить", tile("Серое"));
    await fill(form, { code: "#ff0000" });
    await submit(form);
    expect(sent[0].body).toEqual({ color: [1, 0, 0, 0.35] });
  });

  it("does not call a saved change a failure when the list does not come afterwards", async () => {
    let saved = false;
    await open(() => { saved = true; return {}; }, () => (saved ? refuse("x", 500) : undefined));
    const form = formOf("Изменить", tile("Серое"));
    await fill(form, { name: "Дымчатое" });
    await submit(form);
    await act(flushAsync);
    expect(tile("Серое").querySelector('[role="alert"]')).toBeNull();
    expect(answer(tile("Серое"))).toBe("Сохранено. Список на экране пока старый, обновите страницу.");
  });

  it("shows why a material was refused and keeps the form", async () => {
    await open(() => refuse("«Серое» уже есть в списке.", 409));
    const form = formOf("Добавить стекло", section("Стекло"));
    await fill(form, { name: "Серое", code: "7016" });
    await submit(form);
    await act(flushAsync);
    expect(answer(form.parentElement!)).toBe("«Серое» уже есть в списке.");
    expect(form.querySelector<HTMLInputElement>('[name="code"]')!.value).toBe("7016");
  });
});

describe("prices: services", () => {
  it("switches a service between constant and on request", async () => {
    const sent = await open(() => ({ ...service, metadata: { unit: "order", mode: "ask" } }));
    const when = container.querySelector<HTMLSelectElement>('select[aria-label="Когда считать · Монтаж"]')!;
    expect(when.value).toBe("always");
    await act(async () => {
      when.value = "ask";
      when.dispatchEvent(new Event("change", { bubbles: true }));
      await flushAsync();
    });
    expect(sent[0].url).toContain("/api/pricing/services/service_1");
    expect(sent[0].body).toEqual({ mode: "ask" });
  });

  it("changes the name of a service and shows the sentence of the server", async () => {
    let refused = true;
    const sent = await open(({ body }) => (refused ? refuse("Такое название уже есть.") : { ...service, ...body }));
    const form = formOf("Изменить название", row("Монтаж"));
    await fill(form, { name: "Установка" });
    await submit(form);
    expect(answer(row("Монтаж"))).toBe("Такое название уже есть.");
    refused = false;
    await submit(form);
    expect(sent[1].body).toEqual({ name: "Установка" });
    expect(row("Установка")).toBeDefined();
  });
});

describe("prices: checking a sum", () => {
  const preview = () => section("Проверить расчёт").querySelector("form")!;
  const sum = {
    product: "Вдоль стены", ladder: "175 $ за м²", total_price: 1265, total_kgs: 110600, reason: null, details: {},
    lines: [{ name: "изделие", amount: 1295 }, { name: "скидка за объём", amount: -30 }],
  };

  it("offers every product on sale in groups, own ones too, but not those that cannot be counted or are off", async () => {
    await open();
    const groups = all<HTMLOptGroupElement>("optgroup", preview()).map((one) => [one.label, ...all("option", one).map((o) => o.textContent)]);
    expect(groups).toEqual([
      ["Перегородки в профиле", "Вдоль стены", "Раздвижная, 2 створки", "Распашная дверь"],
      ["Душевые", "Прямая раздвижная"],
    ]);
    expect(choices(preview(), "matting")).toEqual(["Без матировки", "Широкая матовая полоса"]);
    expect(choices(preview(), "frame")).toEqual(["Чёрный"]);
  });

  it("sends the form, the walls it needs, matting, handle, pattern and services, and shows the whole answer", async () => {
    const sent = await open(() => sum);
    await fill(preview(), { product: "base_sliding2_standard" });
    expect(choices(preview(), "form")).toEqual(["Прямая", "Угловая, две стены", "П-образная, три стены", "Створки едут вдоль стены"]);
    expect(preview().querySelector('[name="width_b"]')).toBeNull();
    await fill(preview(), { form: "niche" });
    await fill(preview(), { width_a: "2", width_b: "1.1", width_c: "1.2", matting: "matting_band", glass: "2" });
    for (const name of ["handle", "pattern", "service"]) await click(preview().querySelector<HTMLElement>(`[name="${name}"]`)!);
    await submit(preview());
    expect(sent[0].url).toContain("/api/pricing/preview");
    expect(sent[0].body).toEqual({
      kind: "base_sliding2_standard", form: "niche", height: 2.7, width_a: 2, width_b: 1.1, width_c: 1.2, glass_type: "2", frame_color: "1",
      matting: "matting_band", add_handle: true, complex_pattern: true, services: { service_2: 1 },
    });
    const shown = preview().querySelector(".preview-sum")!.textContent!.replace(/\s/g, " ");
    expect(shown).toContain("Вдоль стены. Цены: 175 $ за м²");
    expect(shown).toContain("Итого 1 265 $ · 110 600 сом");
    expect(shown).toContain("скидка за объём: −30 $");
  });

  it("asks for a handle and a pattern of bars only where the price has them", async () => {
    await open();
    const asked = () => ["handle", "pattern"].filter((name) => preview().querySelector(`[name="${name}"]`));
    expect(asked()).toEqual(["handle", "pattern"]);
    await fill(preview(), { product: "rate_framed_swing" });
    expect(asked()).toEqual(["pattern"]);
    await fill(preview(), { product: "type_3" });
    expect(asked()).toEqual([]);
  });

  it("takes the form of the row when it has one", async () => {
    const sent = await open(() => sum);
    await fill(preview(), { product: "type_1" });
    expect(preview().querySelector('[name="form"]')).toBeNull();
    await submit(preview());
    expect(sent[0].body).toMatchObject({ kind: "type_1", form: "on_wall" });
  });

  it("says why there is no sum", async () => {
    await open(() => ({ ...sum, total_price: null, lines: [], reason: "Не указана цена: «Распашная дверь»." }));
    await submit(preview());
    expect(preview().textContent).toContain("Цену назовёт мастер после замера");
    expect(preview().textContent).toContain("Не указана цена: «Распашная дверь».");
  });

  it("shows the sentence of the server when it cannot count", async () => {
    await open(() => refuse("Такой размер мы не делаем."));
    await submit(preview());
    expect(answer(preview())).toBe("Такой размер мы не делаем.");
  });

  it("removes the old sum when the form or a price changes, also one that is still on its way", async () => {
    let release = () => {};
    let slow = false;
    await open(({ url, body }) => {
      if (url.includes("/policy")) return { ...body, followup_hours: 12 };
      if (!url.includes("/preview")) return { ...service, metadata: { unit: "order", ...body } };
      return slow ? new Promise((resolve) => { release = () => resolve(sum); }) : sum;
    });
    await submit(preview());
    expect(preview().querySelector(".preview-sum")).not.toBeNull();
    await fill(preview(), { height: "2.5" });
    expect(preview().querySelector(".preview-sum")).toBeNull();

    await submit(preview());
    expect(preview().querySelector(".preview-sum")).not.toBeNull();
    const when = container.querySelector<HTMLSelectElement>('select[aria-label="Когда считать · Монтаж"]')!;
    await act(async () => {
      when.value = "ask";
      when.dispatchEvent(new Event("change", { bubbles: true }));
      await flushAsync();
    });
    expect(preview().querySelector(".preview-sum")).toBeNull();

    await submit(preview());
    const policy = container.querySelector<HTMLInputElement>(".policy-row input")!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(policy, "88");
      policy.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(preview().querySelector(".preview-sum")).not.toBeNull();
    await submit(policy.form!);
    expect(preview().querySelector(".preview-sum")).toBeNull();

    slow = true;
    await submit(preview());
    await fill(preview(), { height: "2.6" });
    await act(async () => { release(); await flushAsync(); });
    expect(preview().querySelector(".preview-sum")).toBeNull();
  });
});
