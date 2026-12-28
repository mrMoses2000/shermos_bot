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

const stubFetch = (responses: Record<string, unknown>) => {
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : (input as Request).url;
    for (const path in responses) {
      if (url.includes(path)) {
        return new Response(JSON.stringify(responses[path]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
    }
    return new Response(JSON.stringify({ error: "not stubbed" }), { status: 404 });
  }));
};

describe("PricingEditor — smoke", () => {
  it("renders empty-state when prices list is empty", async () => {
    stubFetch({
      "/api/pricing/prices": { items: [] },
      "/api/pricing/materials": { items: [] },
    });

    await act(async () => {
      root.render(<PricingEditor initData={{ jwt: true }} />);
      await flushAsync();
    });

    expect(container.innerHTML).toContain("Прайс-лист пока не загружен");
  });

  it("renders the prices section heading when prices exist", async () => {
    stubFetch({
      "/api/pricing/prices": {
        items: [
          { id: 1, category: "frame", name: "Алюминий", value: 100, currency: "USD" },
        ],
      },
      "/api/pricing/materials": {
        items: [
          { id: "1", kind: "frame", name: "Серебро", color: [0.8, 0.8, 0.8] },
        ],
      },
    });

    await act(async () => {
      root.render(<PricingEditor initData={{ jwt: true }} />);
      await flushAsync();
    });

    expect(container.textContent).toContain("Материалы и цены");
    expect(container.textContent).toContain("Серебро");
  });

  const auth = { jwt: true } as const;
  const price = (id: string, name: string, category: string, amount: number, metadata = {}, extra = {}) =>
    ({ id, name, category, amount, currency: "USD", updated_at: "2026-12-23T00:00:00Z", metadata, ...extra });
  const gray = price("glass_gray", "Серое, душевые и цельное стекло", "glass", 0, { material: "glass_2", scope: "frameless", unset: true });
  const catalogue = {
    prices: [
      gray,
      price("glass_framed_2", "Серое, в профиле", "glass", 9, { material: "glass_2", scope: "framed" }),
      price("frame_price_2", "Белый, профиль", "frame", 4, { material: "frame_2" }, { currency: "%" }),
      price("addon_matting_band", "Широкая матовая полоса", "addon", 12, { unit: "sqm" }),
      price("addon_handle", "Дверная ручка", "addon", 80, { unit: "piece" }),
      price("service_1", "Монтаж", "service", 50, { unit: "order", mode: "always" }),
    ],
    materials: [
      { id: "glass_1", kind: "glass", name: "Прозрачное", color: [0.85, 0.95, 1, 0.24], is_active: true },
      { id: "glass_2", kind: "glass", name: "Серое", color: [0.2, 0.2, 0.2, 0.35], is_active: true },
      { id: "frame_2", kind: "frame", name: "Белый", color: [1, 1, 1, 1], is_active: false },
    ],
  };
  type Sent = { url: string; method: string; body: Record<string, unknown> };

  async function open(answer: (request: Sent) => unknown = () => ({}), listed: () => unknown[] = () => catalogue.prices) {
    const sent: Sent[] = [];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.method === "PATCH" || init?.method === "POST") {
        const request = { url, method: init.method, body: JSON.parse(String(init.body)) };
        sent.push(request);
        const made = answer(request);
        return made instanceof Response ? made : Response.json(made);
      }
      return Response.json({ items: url.includes("/prices") ? listed() : url.includes("/materials") ? catalogue.materials : [] });
    }));
    await act(async () => { root.render(<PricingEditor initData={auth} />); await flushAsync(); });
    return sent;
  }
  const submit = (form: HTMLFormElement) => act(async () => {
    form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    await flushAsync();
  });
  const tile = (name: string) =>
    [...container.querySelectorAll<HTMLElement>(".material-tile")].find((item) => item.querySelector("h4")?.textContent === name)!;

  it("shows every material together with its prices and saves zero as a price", async () => {
    const sent = await open(() => ({ ...gray, metadata: { material: "glass_2", scope: "frameless" } }));
    expect(tile("Прозрачное").textContent).toContain("Входит в цену изделия");
    expect(tile("Серое").textContent).toContain("В перегородках с профилем9 $/м²");
    expect(tile("Серое").textContent).toContain("В душевых и цельном стеклеУказать цену");
    expect(tile("Белый").textContent).toContain("Нет в продаже");
    expect(tile("Белый").textContent).toContain("Наценка4 %");
    // Matting has its own block and is not repeated among services.
    expect(container.textContent?.split("Широкая матовая полоса")).toHaveLength(2);

    await act(async () => {
      container.querySelector<HTMLElement>('[aria-label="Серое, душевые и цельное стекло: указать цену"]')?.click();
    });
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

  it("adds glass with its prices in one step and keeps an unknown price unknown", async () => {
    const sent = await open(() => ({ id: "glass_ab", name: "Синее", _restored: false }));
    const form = container.querySelector<HTMLInputElement>('input[name="framed"]')!.form!;
    (form.elements.namedItem("name") as HTMLInputElement).value = "Синее";
    (form.elements.namedItem("color") as HTMLInputElement).value = "#0000ff";
    (form.elements.namedItem("framed") as HTMLInputElement).value = "15";
    await submit(form);
    expect(sent[0].url).toContain("/api/pricing/materials");
    expect(sent[0].body).toMatchObject({ kind: "glass", name: "Синее", color: [0, 0, 1, 0.3], framed: 15, frameless: null });
    expect(container.textContent).toContain("«Синее» добавлено");
  });

  it("changes the colour of glass and keeps its transparency", async () => {
    const sent = await open();
    const form = tile("Серое").querySelector("form")!;
    (form.elements.namedItem("color") as HTMLInputElement).value = "#ff0000";
    await submit(form);
    expect(sent[0]).toMatchObject({ method: "PATCH", body: { color: [1, 0, 0, 0.35] } });
    expect(sent[0].body.name).toBeUndefined();
  });

  it("writes down a kind of shower without a price and says that the bot does not count with it", async () => {
    const made = { id: "shower_ab", name: "Угловая", category: "shower", amount: 0, currency: "USD", is_active: true,
      metadata: { unit: "sqm", note: "стекло 8 мм", unset: true } };
    const sent = await open(({ url, body }) => ({ ...made, ...(url.includes("/showers/") ? body : {}) }));
    const list = container.querySelector<HTMLElement>(".shower-list")!;
    expect(list.textContent).toContain("Бот по этому списку пока не считает");
    const form = [...list.querySelectorAll("summary")].find((one) => one.textContent === "Добавить вид душевой")!.parentElement!.querySelector("form")!;
    (form.elements.namedItem("name") as HTMLInputElement).value = "Угловая";
    (form.elements.namedItem("note") as HTMLInputElement).value = "стекло 8 мм";
    await submit(form);
    expect(sent[0].url).toContain("/api/pricing/showers");
    expect(sent[0].body).toEqual({ name: "Угловая", note: "стекло 8 мм", unit: "sqm", amount: null });
    const row = list.querySelector<HTMLElement>(".service-row")!;
    expect(row.textContent).toContain("Указать цену");
    expect(list.textContent).toContain("«Угловая» добавлена в список.");

    await act(async () => { row.querySelector<HTMLButtonElement>("button.btn-secondary")!.click(); await flushAsync(); });
    expect(sent[1]).toMatchObject({ method: "PATCH", body: { is_active: false } });
    expect(sent[1].url).toContain("/api/pricing/showers/shower_ab");
    expect(row.textContent).toContain("Вернуть");
    expect(row.querySelector('[role="status"]')?.textContent).toBe("«Угловая» убрана. Её можно вернуть.");
  });

  it("reads the list of showers again after a refusal and sends only what was edited", async () => {
    const corner = price("shower_1", "Угловая", "shower", 210, { unit: "sqm", note: "" });
    let listed: unknown[] = catalogue.prices;
    const sent = await open(({ method }) => {
      if (method === "PATCH") return { ...corner, metadata: { unit: "sqm", note: "стекло 8 мм" } };
      listed = [...catalogue.prices, corner];  // Somebody else has added it in the meantime.
      return Response.json({ detail: "«Угловая» уже есть в списке." }, { status: 409 });
    }, () => listed);
    const list = container.querySelector<HTMLElement>(".shower-list")!;
    expect(list.querySelector(".service-row")).toBeNull();
    const form = list.querySelector<HTMLFormElement>("form.form-grid")!;
    (form.elements.namedItem("name") as HTMLInputElement).value = "угловая";
    await submit(form);
    await act(flushAsync);
    expect(list.querySelector('[role="alert"]')?.textContent).toBe("«Угловая» уже есть в списке.");
    const row = list.querySelector<HTMLElement>(".service-row")!;
    expect(row.textContent).toContain("Угловая");
    expect((form.elements.namedItem("name") as HTMLInputElement).value).toBe("угловая");

    const edit = row.querySelector("form")!;
    (edit.elements.namedItem("note") as HTMLTextAreaElement).value = "стекло 8 мм";
    await submit(edit);
    expect(sent[1].body).toEqual({ note: "стекло 8 мм" });
  });

  it("switches a service between constant and on request, and checks a sum on the server", async () => {
    const sent = await open(({ url }) => url.includes("/preview")
      ? { total_price: 1265, details: { base_price: 1215, services: [{ name: "Монтаж", amount: 50 }] } }
      : { ...catalogue.prices[5], metadata: { unit: "order", mode: "ask" } });
    const when = container.querySelector<HTMLSelectElement>('select[aria-label="Когда считать · Монтаж"]')!;
    expect(when.value).toBe("always");
    await act(async () => {
      when.value = "ask";
      when.dispatchEvent(new Event("change", { bubbles: true }));
      await flushAsync();
    });
    expect(sent[0].url).toContain("/api/pricing/services/service_1");
    expect(sent[0].body).toEqual({ mode: "ask" });

    await submit(container.querySelector<HTMLInputElement>('input[name="width"]')!.form!);
    expect(sent[1].body).toMatchObject({ partition_type: "sliding_2", width_a: 3, height: 2.7, glass_type: "1", cols: 2 });
    expect(container.textContent).toContain("Итого 1265 $");
    expect(container.textContent).toContain("Монтаж: 50 $");
  });

  it("does not crash when API returns 404 for both endpoints", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ error: "x" }), { status: 404 })),
    );

    await act(async () => {
      root.render(<PricingEditor initData={{ jwt: true }} />);
      await flushAsync();
    });

    // Component falls back to empty arrays in the catch handler, which then
    // hits the empty-state branch.
    expect(container.innerHTML).toContain("Прайс-лист пока не загружен");
  });
});
