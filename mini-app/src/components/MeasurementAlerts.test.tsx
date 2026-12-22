import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import MeasurementAlerts, { type MeasurementAlert } from "./MeasurementAlerts";
import Measurements from "../pages/Measurements";

let container: HTMLDivElement;
let root: Root;
const auth = { jwt: true } as const;

const flushAsync = () => new Promise<void>((resolve) => setTimeout(resolve, 0));

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.unstubAllGlobals();
});

function buttonsByText(label: string) {
  return Array.from(container.querySelectorAll("button")).filter((el) =>
    el.textContent?.includes(label)
  );
}

const sampleAlerts: MeasurementAlert[] = [
  {
    id: 1,
    measurement_id: 101,
    kind: "address_requested",
    scheduled_time: "2026-12-22T10:30:00Z",
    created_at: "2026-12-22T09:15:00Z",
    escalated_at: "2026-12-22T09:45:00Z",
  },
  {
    id: 2,
    measurement_id: 102,
    kind: "client_cancelled",
    scheduled_time: "2026-12-23T06:00:00Z",
    created_at: "2026-12-22T08:00:00Z",
    escalated_at: null,
  },
  {
    id: 3,
    measurement_id: 103,
    kind: "proposal_declined",
    scheduled_time: "2026-12-24T04:00:00Z",
    created_at: "2026-12-22T07:30:00Z",
    escalated_at: null,
  },
];

describe("MeasurementAlerts", () => {
  it("renders nothing when there are no alerts and no error", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Response.json({ items: [] }))
    );

    await act(async () => {
      root.render(<MeasurementAlerts initData={auth} refresh={0} zone="Asia/Bishkek" />);
      await flushAsync();
    });

    expect(container.innerHTML).toBe("");
  });

  it("renders all alert kinds with Bishkek times, escalation badge, and ack distinction", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Response.json({ items: sampleAlerts }))
    );

    await act(async () => {
      root.render(<MeasurementAlerts initData={auth} refresh={0} zone="Asia/Bishkek" />);
      await flushAsync();
    });

    const text = container.textContent ?? "";
    expect(text).toContain("Срочные уведомления · 3");
    expect(text).toContain("Клиент запросил смену адреса");
    expect(text).toContain("Клиент отменил замер");
    expect(text).toContain("Клиент отклонил предложенное время");
    expect(text).toContain("Повторное напоминание");
    expect(text).toContain("Замер №101");
    expect(text).toContain("Замер №102");
    expect(text).toContain("Замер №103");
    // Explicit distinction: ack does not approve address
    expect(text).toContain("не меняются");
    expect(text).toContain("для всей команды");
    // UTC -> Asia/Bishkek (+06:00): 2026-12-22T10:30:00Z -> 22.12.2026, 16:30
    expect(text).toContain("22.12.2026");
    expect(text).toContain("16:30");
    // 2026-12-22T09:45:00Z -> 15:45
    expect(text).toContain("15:45");
    // Cancelled instructions mention Archive
    expect(text).toContain("Архив");
    expect(buttonsByText("Увидел")).toHaveLength(3);
  });

  it("acknowledges only the clicked alert via POST /ack without approving address", async () => {
    const send = vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        expect(url).toBe("/api/measurements/alerts/1/ack");
        expect(init.body).toBe("{}");
        return Response.json({ ok: true });
      }
      return Response.json({ items: sampleAlerts.slice(0, 2) });
    });
    vi.stubGlobal("fetch", send);

    await act(async () => {
      root.render(<MeasurementAlerts initData={auth} refresh={0} zone="Asia/Bishkek" />);
      await flushAsync();
    });

    await act(async () => {
      buttonsByText("Увидел")[0].click();
      await flushAsync();
    });

    const postCalls = send.mock.calls.filter(([, init]) => init?.method === "POST");
    expect(postCalls).toHaveLength(1);
    expect(postCalls[0][0]).toBe("/api/measurements/alerts/1/ack");
    expect(container.textContent).not.toContain("Замер №101");
    expect(container.textContent).toContain("Замер №102");
  });

  it("keeps alert visible and shows server error when ack fails", async () => {
    const send = vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        return Response.json({ detail: "Уведомление уже закрыто." }, { status: 409 });
      }
      return Response.json({ items: [sampleAlerts[0]] });
    });
    vi.stubGlobal("fetch", send);

    await act(async () => {
      root.render(<MeasurementAlerts initData={auth} refresh={0} zone="Asia/Bishkek" />);
      await flushAsync();
    });

    await act(async () => {
      buttonsByText("Увидел")[0].click();
      await flushAsync();
    });

    const alert = container.querySelector('[role="alert"]');
    expect(alert?.textContent).toContain("Уведомление уже закрыто.");
    expect(container.textContent).toContain("Замер №101");
  });

  it("shows fallback Russian error when ack fails without Russian detail", async () => {
    const send = vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        return Response.json({ detail: "Internal error" }, { status: 500 });
      }
      return Response.json({ items: [sampleAlerts[0]] });
    });
    vi.stubGlobal("fetch", send);

    await act(async () => {
      root.render(<MeasurementAlerts initData={auth} refresh={0} zone="Asia/Bishkek" />);
      await flushAsync();
    });

    await act(async () => {
      buttonsByText("Увидел")[0].click();
      await flushAsync();
    });

    const alert = container.querySelector('[role="alert"]');
    expect(alert?.textContent).toContain("Не удалось отметить уведомление №1");
    expect(container.textContent).toContain("Замер №101");
  });

  it("shows an error banner when loading alerts fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Response.json({ detail: "boom" }, { status: 500 }))
    );

    await act(async () => {
      root.render(<MeasurementAlerts initData={auth} refresh={0} zone="Asia/Bishkek" />);
      await flushAsync();
    });

    const alert = container.querySelector('[role="alert"]');
    expect(alert?.textContent).toContain("Не удалось загрузить срочные уведомления");
  });

  it("refetches alerts when refresh prop changes and preserves existing alerts on refresh failure", async () => {
    let calls = 0;
    const send = vi.fn(async () => {
      calls += 1;
      if (calls === 1) return Response.json({ items: [sampleAlerts[0]] });
      return Response.json({ detail: "offline" }, { status: 503 });
    });
    vi.stubGlobal("fetch", send);

    await act(async () => {
      root.render(<MeasurementAlerts initData={auth} refresh={0} zone="Asia/Bishkek" />);
      await flushAsync();
    });
    expect(container.textContent).toContain("Замер №101");

    await act(async () => {
      root.render(<MeasurementAlerts initData={auth} refresh={1} zone="Asia/Bishkek" />);
      await flushAsync();
    });

    expect(send).toHaveBeenCalledTimes(2);
    expect(container.querySelector('[role="alert"]')?.textContent).toContain(
      "Не удалось загрузить срочные уведомления"
    );
    expect(container.textContent).toContain("Замер №101");
  });

  it("renders urgent alert before filters on Measurements even for cancelled visits in archive", async () => {
    const cancelledVisit = {
      id: 102,
      scheduled_time: "2026-12-23T06:00:00Z",
      status: "cancelled",
      address: "ул. Чуй, 1",
    };
    const send = vi.fn(async (url: string) => {
      if (url.endsWith("/alerts")) {
        return Response.json({ items: [sampleAlerts[1]] });
      }
      if (url.endsWith("/followups")) {
        return Response.json({ items: [] });
      }
      return Response.json({ timezone: "Asia/Bishkek", items: [cancelledVisit] });
    });
    vi.stubGlobal("fetch", send);

    await act(async () => {
      root.render(<Measurements initData={auth} />);
      await flushAsync();
    });

    const alertsSection = container.querySelector(".measurement-alerts");
    const filtersBar = container.querySelector(".visit-filters");
    expect(alertsSection).not.toBeNull();
    expect(filtersBar).not.toBeNull();
    expect(
      Boolean(alertsSection!.compareDocumentPosition(filtersBar!) & Node.DOCUMENT_POSITION_FOLLOWING)
    ).toBe(true);
    expect(container.textContent).toContain("Клиент отменил замер");

    act(() => {
      buttonsByText("Архив")[0].click();
    });

    expect(container.textContent).toContain("Клиент отменил замер");
    expect(container.textContent).toContain("ул. Чуй, 1");
  });
});
