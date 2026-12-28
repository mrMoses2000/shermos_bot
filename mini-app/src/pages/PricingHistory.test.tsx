import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import PricingEditor, { type PriceHistoryItem } from "./PricingEditor";
import type { Price } from "../components/PriceCell";
import PriceTable from "../components/PriceTable";
import { KINDS } from "./kinds.fixture";

let container: HTMLDivElement;
let root: Root;
const auth = { jwt: true } as const;

beforeEach(() => {
  vi.stubGlobal("confirm", vi.fn());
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
  vi.restoreAllMocks();
});

const flushAsync = () => new Promise<void>((resolve) => setTimeout(resolve, 0));

const samplePrices: Price[] = [
  {
    id: "p-1",
    name: "Раздвижная 2 створки — стандартное",
    category: "base",
    amount: 120,
    currency: "USD",
    metadata: { partition_type: "sliding_2", glass_category: "standard" },
    look: { group: "framed", opening: "sliding_2" },
  },
];

const sampleHistory: PriceHistoryItem[] = [
  {
    id: 11,
    price_id: "p-1",
    name: "Раздвижная 2 створки — стандартное",
    old_amount: 100,
    new_amount: 120,
    currency: "USD",
    actor: "+996700123456",
    created_at: "2026-12-20T10:30:00Z",
    can_restore: true,
  },
  {
    id: 12,
    price_id: "p-2",
    name: "Монтаж",
    old_amount: null,
    new_amount: 50,
    currency: "USD",
    actor: null,
    created_at: "2026-12-19T18:15:00Z",
    can_restore: true,
  },
  {
    id: 13,
    price_id: "p-3",
    name: "Скидка",
    old_amount: 15,
    new_amount: 10,
    currency: "%",
    actor: "+996 *** 9876",
    created_at: "2026-12-18T05:00:00Z",
    can_restore: false,
  },
];

function findButton(text: string): HTMLButtonElement | undefined {
  return Array.from(container.querySelectorAll("button")).find((el) =>
    el.textContent?.includes(text),
  );
}

function setInputValue(input: HTMLInputElement, value: string) {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

async function openHistory() {
  const details = container.querySelector<HTMLDetailsElement>(".price-history")!;
  const summary = details.querySelector("summary")!;
  await act(async () => {
    summary.click();
    if (!details.open) {
      details.open = true;
      details.dispatchEvent(new Event("toggle"));
    }
    await flushAsync();
  });
}

describe("PricingEditor price history", () => {
  it("loads history on open and shows old → new, Bishkek time, masked actor, and gated restore", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : (input as Request).url;
      if (url.includes("/api/pricing/history")) return Response.json({ items: sampleHistory });
      if (url.includes("/api/pricing/prices")) return Response.json({ items: samplePrices });
      if (url.includes("/api/pricing/materials")) return Response.json({ items: [] });
      if (url.includes("/api/pricing/kinds")) return Response.json(KINDS);
      return Response.json({ items: [] });
    });
    vi.stubGlobal("fetch", fetchMock);

    await act(async () => {
      root.render(<PricingEditor initData={auth} />);
      await flushAsync();
    });

    // History is not fetched until opened.
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/api/pricing/history"))).toBe(false);

    await openHistory();

    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/api/pricing/history"))).toBe(true);
    const text = container.textContent || "";
    expect(text).toContain("Раздвижная 2 створки — стандартное");
    expect(text).toContain("100 USD → 120 USD");
    expect(text).toContain("— → 50 USD");
    expect(text).toContain("15% → 10%");
    // 2026-12-20T10:30:00Z in Asia/Bishkek (UTC+6) is 16:30
    expect(text).toContain("16:30");
    // Raw phone is masked; already-masked actor is preserved; null shows fallback.
    expect(text).not.toContain("+996700123456");
    expect(text).toContain("•••3456");
    expect(text).toContain("+996 *** 9876");
    expect(text).toContain("Не указан");

    // Only the entry with can_restore && old_amount != null offers restore.
    const restoreButtons = Array.from(container.querySelectorAll(".price-history-restore"));
    expect(restoreButtons).toHaveLength(1);
  });

  it("cancels restore when window.confirm returns false", async () => {
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(false);
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : (input as Request).url;
      if (url.includes("/api/pricing/history")) return Response.json({ items: [sampleHistory[0]] });
      if (url.includes("/api/pricing/prices")) return Response.json({ items: samplePrices });
      if (url.includes("/api/pricing/materials")) return Response.json({ items: [] });
      if (url.includes("/api/pricing/kinds")) return Response.json(KINDS);
      return Response.json({});
    });
    vi.stubGlobal("fetch", fetchMock);

    await act(async () => {
      root.render(<PricingEditor initData={auth} />);
      await flushAsync();
    });
    await openHistory();

    await act(async () => {
      findButton("Восстановить")!.click();
      await flushAsync();
    });

    expect(confirmSpy).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/restore"))).toBe(false);
  });

  it("posts restore, updates price, and refreshes history on success", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    let historyCalls = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : (input as Request).url;
      if (url.includes("/api/pricing/history/11/restore") && init?.method === "POST") {
        expect(init.body).toBe("{}");
        return Response.json({ ...samplePrices[0], amount: 100 });
      }
      if (url.includes("/api/pricing/history")) {
        historyCalls += 1;
        return Response.json({
          items: historyCalls === 1
            ? [sampleHistory[0]]
            : [{ ...sampleHistory[0], can_restore: false }],
        });
      }
      if (url.includes("/api/pricing/prices")) return Response.json({ items: samplePrices });
      if (url.includes("/api/pricing/materials")) return Response.json({ items: [] });
      if (url.includes("/api/pricing/kinds")) return Response.json(KINDS);
      return Response.json({});
    });
    vi.stubGlobal("fetch", fetchMock);

    await act(async () => {
      root.render(<PricingEditor initData={auth} />);
      await flushAsync();
    });
    await openHistory();

    await act(async () => {
      findButton("Восстановить")!.click();
      await flushAsync();
    });

    expect(container.textContent).toContain("восстановлена");
    expect(container.textContent).toContain("100 $/м²");
    expect(historyCalls).toBe(2);
    expect(container.querySelectorAll(".price-history-restore")).toHaveLength(0);
  });

  it("reloads prices and history on 409 stale conflict during restore", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    let pricesCalls = 0;
    let historyCalls = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : (input as Request).url;
      if (url.includes("/api/pricing/history/11/restore") && init?.method === "POST") {
        return Response.json({ detail: "Цена уже изменилась." }, { status: 409 });
      }
      if (url.includes("/api/pricing/history")) {
        historyCalls += 1;
        return Response.json({
          items: historyCalls === 1
            ? [sampleHistory[0]]
            : [{ ...sampleHistory[0], new_amount: 140, can_restore: false }],
        });
      }
      if (url.includes("/api/pricing/prices")) {
        pricesCalls += 1;
        return Response.json({
          items: [{ ...samplePrices[0], amount: pricesCalls === 1 ? 120 : 140 }],
        });
      }
      if (url.includes("/api/pricing/materials")) return Response.json({ items: [] });
      if (url.includes("/api/pricing/kinds")) return Response.json(KINDS);
      return Response.json({});
    });
    vi.stubGlobal("fetch", fetchMock);

    await act(async () => {
      root.render(<PricingEditor initData={auth} />);
      await flushAsync();
    });
    await openHistory();

    await act(async () => {
      findButton("Восстановить")!.click();
      await flushAsync();
    });

    expect(container.textContent).toContain("Цена уже изменилась.");
    expect(pricesCalls).toBe(2);
    expect(historyCalls).toBe(2);
    expect(container.textContent).toContain("140 $/м²");
  });

  it("refreshes open history after editing a price", async () => {
    let historyCalls = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : (input as Request).url;
      if (url.includes("/api/pricing/prices/p-1") && init?.method === "PATCH") {
        return Response.json({ ...samplePrices[0], amount: 135 });
      }
      if (url.includes("/api/pricing/history")) {
        historyCalls += 1;
        return Response.json({ items: [sampleHistory[0]] });
      }
      if (url.includes("/api/pricing/prices")) return Response.json({ items: samplePrices });
      if (url.includes("/api/pricing/materials")) return Response.json({ items: [] });
      if (url.includes("/api/pricing/kinds")) return Response.json(KINDS);
      return Response.json({});
    });
    vi.stubGlobal("fetch", fetchMock);

    await act(async () => {
      root.render(<PricingEditor initData={auth} />);
      await flushAsync();
    });
    await openHistory();
    expect(historyCalls).toBe(1);

    await act(async () => {
      findButton("120")!.click();
    });
    const input = container.querySelector<HTMLInputElement>(".inline-number-input")!;
    await act(async () => {
      setInputValue(input, "135");
      input.form!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
      await flushAsync();
    });

    expect(historyCalls).toBe(2);
  });
});

describe("PriceTable duplicate save & unsaved draft UX", () => {
  it("prevents duplicate PATCH calls when submitted twice while saving", async () => {
    let resolvePatch!: (value: Response) => void;
    const fetchMock = vi.fn(
      () =>
        new Promise<Response>((resolve) => {
          resolvePatch = resolve;
        }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const onPriceSaved = vi.fn();

    await act(async () => {
      root.render(
        <PriceTable
          initData={auth}
          kinds={KINDS}
          prices={samplePrices}
          reload={vi.fn(async () => undefined)}
          onPriceSaved={onPriceSaved}
        />,
      );
    });

    act(() => {
      findButton("120")!.click();
    });
    const form = container.querySelector<HTMLFormElement>(".inline-price")!;
    const input = form.querySelector<HTMLInputElement>(".inline-number-input")!;
    act(() => {
      setInputValue(input, "150");
    });

    expect(container.textContent).toContain("Не сохранено");

    await act(async () => {
      form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
      form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);

    await act(async () => {
      resolvePatch(Response.json({ ...samplePrices[0], amount: 150 }));
      await flushAsync();
    });

    expect(onPriceSaved).toHaveBeenCalledTimes(1);
  });

  it("keeps the editor open with the draft when save fails and resets on cancel", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Response.json({ detail: "fail" }, { status: 500 })),
    );

    await act(async () => {
      root.render(
        <PriceTable
          initData={auth}
          kinds={KINDS}
          prices={samplePrices}
          reload={vi.fn(async () => undefined)}
          onPriceSaved={vi.fn()}
        />,
      );
    });

    act(() => {
      findButton("120")!.click();
    });
    const input = container.querySelector<HTMLInputElement>(".inline-number-input")!;
    act(() => {
      setInputValue(input, "199");
    });

    await act(async () => {
      input.form!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
      await flushAsync();
    });

    // Draft stays open with inline error instead of silently closing.
    const stillOpen = container.querySelector<HTMLInputElement>(".inline-number-input");
    expect(stillOpen).not.toBeNull();
    expect(stillOpen!.value).toBe("199");
    expect(container.textContent).toContain("Не удалось сохранить.");

    act(() => {
      findButton("Отмена")!.click();
    });
    expect(container.querySelector(".inline-number-input")).toBeNull();
  });
});
