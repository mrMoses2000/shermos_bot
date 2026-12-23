/**
 * Smoke tests for the CMS pages — only Login was tested before, so any
 * regression in PricingEditor / Materials / Orders / etc. would have shipped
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
import MaterialsPage from "./Materials";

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

    expect(container.innerHTML).toContain("Цены");
  });

  it("lists every kind of glass, asks for missing prices and saves zero as a price", async () => {
    const row = (id: string, name: string, category: string, amount: number, metadata = {}) =>
      ({ id, name, category, amount, currency: "USD", updated_at: "2026-12-23T00:00:00Z", metadata: { unit: "sqm", ...metadata } });
    const gray = row("glass_gray", "Серое (графит)", "glass", 0, { glass_type: "2", unset: true });
    const sent: { url: string; body: unknown }[] = [];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.method === "PATCH") {
        sent.push({ url, body: JSON.parse(String(init.body)) });
        return new Response(JSON.stringify({ ...gray, metadata: { glass_type: "2", unit: "sqm" } }), { status: 200 });
      }
      if (!url.includes("/prices")) return new Response(JSON.stringify({ items: [] }), { status: 200 });
      return new Response(JSON.stringify({ items: [
        gray,
        row("glass_bronze", "Бронза", "glass", 9, { glass_type: "3" }),
        row("addon_matting_band", "Широкая матовая полоса", "addon", 12),
        row("addon_handle", "Дверная ручка", "addon", 80, { unit: "piece" }),
      ] }), { status: 200 });
    }));
    await act(async () => {
      root.render(<PricingEditor initData={{ jwt: true }} />);
      await flushAsync();
    });

    const looks = [...container.querySelectorAll(".glass-look")].map((look) => look.closest("tr")?.textContent ?? "");
    expect(looks).toHaveLength(4);
    expect(looks[0]).toContain("Прозрачное");
    expect(looks[1]).toContain("Серое (графит)Указать цену");
    expect(looks[2]).toContain("Бронза9 $/м²");
    // Matting is not repeated among the other extras.
    expect(container.textContent?.split("Широкая матовая полоса")).toHaveLength(2);

    await act(async () => { container.querySelector<HTMLElement>('[aria-label="Серое (графит): указать цену"]')?.click(); });
    const field = container.querySelector<HTMLInputElement>(".inline-price input")!;
    expect(field.value).toBe("");
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, "0");
      field.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () => {
      field.form!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
      await flushAsync();
    });
    expect(sent).toHaveLength(1);
    expect(sent[0].url).toContain("/api/pricing/prices/glass_gray");
    expect(sent[0].body).toMatchObject({ amount: 0 });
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

describe("Materials — smoke", () => {
  it("renders without crashing on empty API responses", async () => {
    stubFetch({
      "/api/pricing/materials": { items: [] },
      "/api/pricing/codegen/tasks": { items: [] },
    });

    await act(async () => {
      root.render(<MaterialsPage initData={{ jwt: true }} />);
      await flushAsync();
    });

    // Some marker that the materials page actually mounted (any text from
    // the component is fine for a smoke test — we just want no JS exception).
    expect(container.innerHTML.length).toBeGreaterThan(0);
  });

  it("displays material when API returns one", async () => {
    stubFetch({
      "/api/pricing/materials": {
        items: [
          {
            id: "1",
            kind: "frame",
            name: "Чёрный матовый",
            color: [0.1, 0.1, 0.1],
            is_active: true,
          },
        ],
      },
      "/api/pricing/codegen/tasks": { items: [] },
    });

    await act(async () => {
      root.render(<MaterialsPage initData={{ jwt: true }} />);
      await flushAsync();
    });

    expect(container.innerHTML).toContain("Чёрный матовый");
  });
});
