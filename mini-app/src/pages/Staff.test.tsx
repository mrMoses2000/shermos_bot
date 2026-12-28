import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import PolicyField from "../components/Policy";
import { sections } from "../components/Layout";
import Measurements from "./Measurements";
import MeasurementCalendar from "../components/MeasurementCalendar";

let container: HTMLDivElement;
let root: Root;
const auth = { jwt: true } as const;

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

function button(label: string) {
  return Array.from(container.querySelectorAll("button")).find(el => el.textContent?.includes(label))!;
}

function type(value: string) {
  const input = container.querySelector("input")!;
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new Event("input", {bubbles: true}));
  });
}

it("limits master navigation to visits and orders", () => {
  expect(sections(true).map(s => s.id)).toEqual(["measurements", "orders"]);
  expect(sections(false).some(s => s.id === "pricing")).toBe(true);
});

it("validates the KGS rate and sends only the changed field", async () => {
  const send = vi.fn(async (_url: string, init: RequestInit) =>
    Response.json({usd_kgs: init.method === "PATCH" ? 87.1234 : null, followup_hours: 12}));
  vi.stubGlobal("fetch", send);
  await act(async () => root.render(<PolicyField field="usd_kgs" initData={auth}/>));
  for (const value of ["0", "87,12345", "-2", "100001"]) {
    type(value);
    expect(button("Сохранить").disabled).toBe(true);
  }
  type("87,1234");
  expect(button("Сохранить").disabled).toBe(false);
  await act(async () => button("Сохранить").click());
  expect(send).toHaveBeenLastCalledWith("/api/pricing/policy", expect.objectContaining({
    method: "PATCH", body: JSON.stringify({usd_kgs: 87.1234}),
  }));
  expect(container.textContent).toContain("Изменение сохранено");
});

it("allows follow-ups to be disabled but rejects fractional hours", async () => {
  vi.stubGlobal("fetch", async () => Response.json({usd_kgs: null, followup_hours: 24}));
  await act(async () => root.render(<PolicyField field="followup_hours" initData={auth}/>));
  for (const value of ["1.5", "-1", "721"]) {
    type(value);
    expect(button("Сохранить").disabled).toBe(true);
  }
  type("0");
  expect(button("Сохранить").disabled).toBe(false);
});

it("sends the exact pending address and shows the server conflict without claiming success", async () => {
  const send = vi.fn(async (url: string, init: RequestInit) => {
    if (init.method === "POST") return Response.json({detail:"Адрес уже изменён."}, {status:409});
    return Response.json({
      timezone: "Asia/Bishkek",
      items: url.endsWith("/followups") ? [] : [{
        id: 7, scheduled_time: new Date(Date.now() + 3600000).toISOString(),
        status: "confirmed", address: "Старый", pending_address: "Новый",
      }],
    });
  });
  vi.stubGlobal("fetch", send);
  await act(async () => root.render(<Measurements initData={auth}/>));
  expect(container.textContent).toContain("До выезда");
  await act(async () => button("Принять адрес").click());
  expect(send).toHaveBeenCalledWith("/api/measurements/7/address", expect.objectContaining({
    method: "POST", body: JSON.stringify({accept:true, address:"Новый"}),
  }));
  expect(container.textContent).toContain("Адрес уже изменён.");
  expect(container.textContent).not.toContain("Уведомление в очереди");
});

it("closes a task by its last message id, without sending a chat message", async () => {
  // Only a master has this list here. The owner has it among the clients without a visit.
  vi.stubGlobal("fetch", async () => Response.json({ timezone: "Asia/Bishkek", items: [] }));
  await act(async () => root.render(<Measurements initData={auth}/>));
  expect(container.textContent).not.toContain("Связаться");
  act(() => root.render(<p/>));
  vi.stubGlobal("localStorage", { getItem: () => `x.${btoa(JSON.stringify({ role: "master" }))}.x`, setItem() {}, removeItem() {} });
  const send = vi.fn(async (url: string, _init: RequestInit) => Response.json({
    timezone: "Asia/Bishkek",
    items: url.endsWith("/followups") ? [{name:"Тест", chat_id:42, last_id:567, last_at:"2026-12-01T10:00:00Z"}] : [],
  }));
  vi.stubGlobal("fetch", send);
  await act(async () => root.render(<Measurements initData={auth}/>));
  act(() => button("Связаться").click());
  await act(async () => button("Закрыть задачу").click());
  expect(send).toHaveBeenCalledWith("/api/measurements/followups/567/dismiss", expect.objectContaining({method:"POST"}));
  expect(send.mock.calls.filter(([, init]) => init.method === "POST")).toHaveLength(1);
});

it("keeps cancellation available when the address decision has expired", () => {
  const visit = {
    id: 10, scheduled_time: new Date(Date.now() - 60000).toISOString(),
    status: "confirmed", address: "Старый", pending_address: "Новый",
  };
  act(() => root.render(<MeasurementCalendar items={[visit]} zone="Asia/Bishkek" busy={false} decide={vi.fn()}/>));
  expect(container.textContent).toContain("Время замера прошло");
  expect(container.textContent).toContain("Отменить замер");
  expect(container.textContent).not.toContain("Принять адрес");
});
