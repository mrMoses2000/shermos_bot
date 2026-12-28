import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ConfirmButton from "../components/ConfirmButton";
import MeasurementCalendar, { type Measurement } from "../components/MeasurementCalendar";
import OrderTape from "../components/OrderTape";
import { amount, dateKey, dayLabel, plural, span } from "../format";
import ChatHost from "../components/ChatHost";
import Conversation from "../components/Conversation";
import Chats from "./Chats";
import Dashboard from "./Dashboard";
import Orders from "./Orders";

let container: HTMLDivElement;
let root: Root;
const auth = { jwt: true } as const;
const hour = 3600000;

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

const text = () => container.textContent ?? "";
const button = (label: string) =>
  Array.from(container.querySelectorAll("button")).find((el) => el.textContent?.includes(label))!;

type Reply = Record<string, unknown>;
function server(routes: Record<string, Reply | (() => Reply)>) {
  const send = vi.fn(async (url: string, init?: RequestInit) => {
    const key = Object.keys(routes).find((part) => url.includes(part) && (init?.method ?? "GET") === "GET");
    if (!key && init?.method && init.method !== "GET") return Response.json({ ok: true });
    if (!key) return Response.json({ detail: "fail" }, { status: 500 });
    const reply = routes[key];
    return Response.json(typeof reply === "function" ? reply() : reply);
  });
  vi.stubGlobal("fetch", send);
  return send;
}

const order = {
  request_id: "a41f7c20-demo", chat_id: 996700000101, status: "new", client_name: "Айгерим", title: "Раздвижная, 2 створки",
  progress: 0.5, visit_status: "scheduled", visit_time: "2026-12-24T09:30:00Z",
  details_json: { partition_type: "sliding_2", shape: "Прямая", width_a: 3, height: 2.6 },
  render_paths: { "0deg": "a.png", photo: "b.jpg" },
  price: { total_price: 1170, currency: "USD", total_kgs: 102316.5 }, preview: "https://cabinet.test/o/token",
};

describe("formats", () => {
  it("writes days, durations and money in plain Russian", () => {
    const now = Date.parse("2026-12-22T17:30:00Z"); // 23:30 in Bishkek
    expect(dayLabel("2026-12-22T10:00:00Z", undefined, now)).toBe("Сегодня, 22 декабря");
    expect(dayLabel("2026-12-22T18:10:00Z", undefined, now)).toBe("Завтра, 23 декабря");
    expect(dayLabel("2026-12-24T09:30:00Z", undefined, now)).toBe("Четверг, 24 декабря");
    expect(dateKey("2026-12-22T18:10:00Z")).toBe("2026-12-23");
    expect(span(90 * 60000).replace(/\s/g, " ")).toBe("1 ч 30 мин");
    expect([1, 3, 5, 11, 22].map((n) => plural(n, "дело", "дела", "дел"))).toEqual(["дело", "дела", "дел", "дел", "дела"]);
    expect(amount(102316.5, "KGS").replace(/\s/g, " ")).toBe("102 316,50 KGS");
    expect(amount(undefined, "USD")).toBe("—");
  });
});

describe("OrderTape", () => {
  it("marks the current stage and hides itself for a cancelled order", () => {
    act(() => root.render(<OrderTape position={3} />));
    expect(container.querySelector('[aria-current="step"]')?.textContent).toBe("В работе");
    expect(container.querySelector<HTMLElement>(".tape-fill")?.style.width).toBe("75%");
    act(() => root.render(<OrderTape position={null} />));
    expect(container.querySelector(".tape")).toBeNull();
  });
});

describe("ConfirmButton", () => {
  it("acts only on the second tap and folds back on Escape", () => {
    const act2 = vi.fn();
    act(() => root.render(<ConfirmButton label="Отменить" question="Точно?" confirmLabel="Да" onConfirm={act2} />));
    act(() => button("Отменить").click());
    expect(act2).not.toHaveBeenCalled();
    expect(document.activeElement?.textContent).toBe("Не менять");
    act(() => { document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" })); });
    expect(document.activeElement).toBe(button("Отменить"));
    act(() => button("Отменить").click());
    act(() => button("Да").click());
    expect(act2).toHaveBeenCalledTimes(1);
  });
});

describe("Orders", () => {
  it("shows staff the picture that the client sent, and only when there is one", async () => {
    const withPhoto = { ...order, details_json: { ...order.details_json, client_example: true } };
    const send = server({ "/example": { any: "picture" }, "/api/orders": { items: [withPhoto, { ...order, request_id: "b0000000-demo" }] } });
    await act(async () => root.render(<Orders initData={auth} />));
    for (const top of container.querySelectorAll<HTMLButtonElement>(".order-top")) await act(async () => top.click());
    expect(container.querySelectorAll(".client-example")).toHaveLength(1);
    const asked = send.mock.calls.filter(([url]) => url.includes("/example"));
    expect(asked).toHaveLength(1);
    expect(asked[0][0]).toContain("/api/orders/a41f7c20-demo/example");
  });

  it("shows the glass, the profile and the rest in an opened order", async () => {
    server({ "/api/orders": () => ({ items: [{ ...order, about: "Матовое · чёрный матовый · с ручкой" }] }) });
    await act(async () => root.render(<Orders initData={auth} />));
    expect(text()).not.toContain("с ручкой");
    act(() => container.querySelector<HTMLButtonElement>(".order-top")!.click());
    expect(container.querySelector(".order-more")!.textContent).toContain("Матовое · чёрный матовый · с ручкой");
  });

  it("shows the final picture in every opened order, and a door closed and open", async () => {
    const both = { ...order, request_id: "b2", render_paths: { ...order.render_paths, photo_open: "c.jpg" } };
    server({ "/api/orders": () => ({ items: [order, both] }) });
    await act(async () => root.render(<Orders initData={auth} />));
    act(() => container.querySelectorAll<HTMLButtonElement>(".order-top").forEach((row) => row.click()));
    const shown = [...container.querySelectorAll(".order-more")].map((card) => [...card.querySelectorAll(".order-states figure")]
      .map((one) => [one.textContent, one.querySelector("img")?.getAttribute("src"), one.querySelector("a")?.getAttribute("href")]));
    const link = "https://cabinet.test/o/token/render/";
    expect(shown).toEqual([
      [["", link + "photo?w=960", link + "photo"]],
      [["Закрыта", link + "photo?w=960", link + "photo"], ["Открыта", link + "photo_open?w=960", link + "photo_open"]],
    ]);
    act(() => { container.querySelector(".order-states img")!.dispatchEvent(new Event("error")); });
    expect(text()).toContain("Картинка не загрузилась. Обновите страницу.");
    expect(container.querySelectorAll(".order-states img")).toHaveLength(2);
  });

  it("says that a picture is being drawn and shows it as soon as it is ready", async () => {
    vi.useFakeTimers();
    try {
      let paths: Record<string, string> = { "0deg": "a.png" };
      let turn = 0;
      const ready = { ...order, request_id: "b2" };
      const never = { ...order, request_id: "c3", render_paths: { "0deg": "a.png" } };
      const send = server({ "/api/orders": () => ({ items: [
        { ...order, render_paths: paths, drawing: !paths.photo }, ready, never].map((one) => ({ ...one, preview: `https://cabinet.test/o/t${turn}` })) }) });
      await act(async () => root.render(<Orders initData={auth} />));
      act(() => container.querySelectorAll<HTMLButtonElement>(".order-top").forEach((row) => row.click()));
      const cards = () => [...container.querySelectorAll(".order-more")];
      const image = (card: number) => cards()[card].querySelector(".order-states img")?.getAttribute("src");
      expect(cards()[0].textContent).toContain("Рисуем картинку, она появится здесь сама через несколько минут.");
      expect(cards()[1].textContent).not.toContain("Рисуем");
      expect(cards()[2].textContent).toContain("Картинки у этого заказа нет.");
      [paths, turn] = [{ "0deg": "a.png", photo: "photo_1.jpg" }, 1];
      await act(async () => { await vi.advanceTimersByTimeAsync(20000); });
      expect(image(0)).toBe("https://cabinet.test/o/t1/render/photo?w=960");
      expect(image(1)).toBe("https://cabinet.test/o/t0/render/photo?w=960"); // The same file is not loaded again.
      expect(cards()[0].textContent).not.toContain("Рисуем");
      const asked = () => send.mock.calls.filter(([url]) => url.startsWith("/api/orders")).length;
      const before = asked();
      await act(async () => { await vi.advanceTimersByTimeAsync(60000); });
      expect(asked()).toBe(before); // Nothing is drawn any more, so nobody asks again.
    } finally {
      vi.useRealTimers();
    }
  });

  it("is not disturbed by the reload for a picture: a late answer, a lost one and a new order change nothing under the hand", async () => {
    vi.useFakeTimers();
    try {
      let status = "new";
      let answer: "at once" | "late" | "lost" = "at once";
      let more: object[] = [];
      let release = () => {};
      const list = () => ({ items: [...more, { ...order, status, drawing: true }] });
      vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
        if (init?.method === "PATCH") { status = "cancelled"; return Response.json({ ok: true }); }
        if (!url.includes("/api/orders")) return Response.json({ items: [] });
        const now = list();
        if (answer === "lost") throw new TypeError("offline");
        if (answer === "late") await new Promise<void>((done) => { release = done; });
        return Response.json(now);
      }));
      const tick = () => act(async () => { await vi.advanceTimersByTimeAsync(20000); });
      await act(async () => root.render(<Orders initData={auth} />));
      act(() => container.querySelector<HTMLButtonElement>(".order-top")!.click());

      answer = "lost";
      await tick();
      expect(container.querySelector('[role="alert"]')).toBeNull();
      answer = "at once";
      more = [{ ...order, request_id: "new" }];
      await tick();
      expect(container.querySelectorAll(".order")).toHaveLength(1);

      more = [];
      answer = "late";
      await tick();
      answer = "at once";
      await act(async () => button("Отменить заказ").click());
      await act(async () => button("Да, отменить").click());
      expect(text()).toContain("Заказ отменён.");
      expect(text()).toContain("Архив 1");
      await act(async () => { release(); await vi.advanceTimersByTimeAsync(10); });
      expect(text()).toContain("Архив 1");
    } finally {
      vi.useRealTimers();
    }
  });

  it("opens an order in place, moves it to the next stage and reloads the list", async () => {
    let status = "new";
    const send = server({ "/api/orders": () => ({ items: [{ ...order, status, progress: status === "new" ? 0.5 : 2 }] }) });
    await act(async () => root.render(<Orders initData={auth} />));
    expect(text()).toContain("Раздвижная, 2 створки");
    expect(text()).toContain("3 × 2,6 м · Айгерим");
    expect(text()).toContain("Назначен замер");
    expect(container.querySelector("img")?.getAttribute("src")).toBe("https://cabinet.test/o/token/render/photo?w=320");
    expect(container.querySelector(".tape")).toBeNull();
    act(() => container.querySelector<HTMLButtonElement>(".order-top")!.click());
    expect(container.querySelector('[aria-current="step"]')?.textContent).toBe("Замер");
    status = "confirmed";
    await act(async () => button("Заказ согласован").click());
    expect(send).toHaveBeenCalledWith("/api/orders/a41f7c20-demo/status", expect.objectContaining({
      method: "PATCH", body: JSON.stringify({ status: "confirmed" }),
    }));
    expect(text()).toContain("Этап заказа: согласован.");
    expect(button("Взять в работу")).toBeTruthy();
  });

  it("says that the visit stays when the order is cancelled", async () => {
    const send = server({ "/api/orders": { items: [order] } });
    await act(async () => root.render(<Orders initData={auth} />));
    act(() => container.querySelector<HTMLButtonElement>(".order-top")!.click());
    act(() => button("Отменить заказ").click());
    expect(text()).toContain("Замер останется в календаре");
    expect(send.mock.calls.some(([, init]) => init?.method === "PATCH")).toBe(false);
    await act(async () => button("Да, отменить").click());
    expect(send).toHaveBeenCalledWith("/api/orders/a41f7c20-demo/status", expect.objectContaining({
      body: JSON.stringify({ status: "cancelled" }),
    }));
  });

  it("does not call a failed request an empty list", async () => {
    server({});
    await act(async () => root.render(<Orders initData={auth} />));
    expect(container.querySelector('[role="alert"]')?.textContent).toContain("Не удалось загрузить заказы");
    expect(text()).not.toContain("Текущих заказов нет");
    expect(text()).toContain("Текущие —");
  });
});

describe("Visit card", () => {
  const visit = {
    id: 3, scheduled_time: new Date(Date.now() + 26 * hour).toISOString(), status: "scheduled",
    address: "ул. Токтогула 112", client_name: "Айгерим", client_phone: "+996 700 000 101",
  };

  it("offers only free time and sends the chosen slot", async () => {
    server({ "/slots/": { slots: ["10:00", "14:15"] } });
    const decide = vi.fn();
    await act(async () => root.render(
      <MeasurementCalendar items={[visit]} zone="Asia/Bishkek" busy={false} decide={decide} initData={auth} />));
    expect(container.querySelector('a[href="tel:+996700000101"]')).not.toBeNull();
    await act(async () => button("Перенести").click());
    expect(button("Выберите время").disabled).toBe(true);
    act(() => button("14:15").click());
    act(() => button("Предложить").click());
    const [id, action, body] = decide.mock.calls[0];
    expect([id, action, body.time]).toEqual([3, "proposal", "14:15"]);
    expect(body.date).toMatch(/^\d{4}-\d{2}-\d{2}$/);
  });

  it("falls back to manual date entry when free time is unavailable", async () => {
    server({});
    await act(async () => root.render(
      <MeasurementCalendar items={[visit]} zone="Asia/Bishkek" busy={false} decide={vi.fn()} initData={auth} />));
    await act(async () => button("Перенести").click());
    expect(container.querySelector('input[type="datetime-local"]')).not.toBeNull();
  });

  it("shows the master what the client asked for, but not after the visit is closed", () => {
    const notes = "Клиент просит: взять образцы серого стекла.";
    const draw = (status: string) => act(() => root.render(
      <MeasurementCalendar items={[{ ...visit, status, notes }]} zone="Asia/Bishkek" busy={false} decide={vi.fn()} />));
    draw("confirmed");
    expect(text()).toContain(notes);
    draw("cancelled");
    expect(text()).not.toContain(notes);
  });

  it("needs a reason before it cancels", async () => {
    const decide = vi.fn();
    act(() => root.render(<MeasurementCalendar items={[visit]} zone="Asia/Bishkek" busy={false} decide={decide} />));
    act(() => button("Отменить замер").click());
    expect(button("Отменить и сообщить").disabled).toBe(true);
    const input = container.querySelector("input")!;
    act(() => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, " Мастер заболел ");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    act(() => button("Отменить и сообщить").click());
    expect(decide).toHaveBeenCalledWith(3, "cancel", { reason: "Мастер заболел" });
  });
});

describe("Dashboard", () => {
  const stats = { total_orders: 18, total_revenue: 12450, orders_today: 3, pending_measurements: 5 };

  it("puts decisions first and counts them", async () => {
    const at = (h: number) => new Date(Date.now() + h * hour).toISOString();
    server({
      "/api/measurements/2/chat": talk,
      "/alerts": { items: [] },
      "/api/measurements": { timezone: "Asia/Bishkek", items: [
        { id: 1, scheduled_time: at(50), status: "scheduled", address: "Ждёт ответа" },
        { id: 2, scheduled_time: at(3), status: "confirmed", address: "Уже решён" },
        { id: 4, scheduled_time: at(-3), status: "confirmed", address: "Прошёл" },
        { id: 5, scheduled_time: at(-90), status: "completed", address: "Архивный" },
      ] },
      "/api/orders": { items: [order] },
      "/api/analytics/dashboard": stats,
      "/api/chats?undecided=true": { timezone: "Asia/Bishkek", more: false, items: ["Г", "А", "Б", "В", "Д", "Е"].map((name, n) => ({ ...person, chat_id: n + 1, name, waits: false, task: n ? null : 5, need: n ? "" : "word" })) },
    });
    await act(async () => root.render(<ChatHost initData={auth}><Dashboard initData={auth} /></ChatHost>));
    expect(container.querySelector("h1")?.textContent).toBe("2 дела ждут вашего решения"); // Only what stands right under it.
    expect(text()).toContain("Без замера: 1 клиенту пора написать. Список внизу.");
    const blocks = Array.from(container.querySelectorAll(".block"));
    const under = (title: string) => blocks.find((el) => el.querySelector("h2")?.textContent === title)!;
    expect(blocks.map((el) => el.querySelector("h2")?.textContent)).toEqual(
      ["Замеры ждут решения", "Ближайшие замеры", "Текущие заказы", "Пока без замера", "За 30 дней"]);
    // In the order of the server, and nobody stands on the page twice.
    expect(Array.from(under("Пока без замера").querySelectorAll("h3")).map((el) => el.textContent)).toEqual(["Г", "А", "Б", "В", "Д"]);
    expect(under("Пока без замера").textContent?.match(/Пора написать/g)).toHaveLength(1);
    expect(container.querySelector('a[href="#orders/undecided"]')).not.toBeNull();
    const cards = Array.from(container.querySelectorAll(".visit h3")).map((el) => el.textContent);
    expect(cards).toEqual(["Прошёл", "Ждёт ответа"]);
    expect(container.querySelector(".agenda")?.textContent).toContain("Уже решён");
    expect(text()).not.toContain("Архивный");
    expect(text()).toMatch(/12\s450 USD/);
    expect(container.querySelector('a[href="#gallery/add"]')?.textContent).toContain("Загрузить фото");
    await act(async () => container.querySelector<HTMLButtonElement>(".agenda button")!.click());
    expect(container.querySelector("dialog")?.textContent).toContain("Сколько стоит?");
  });

  it("says who waits for an answer and how many are not shown", async () => {
    const silent = Array.from({ length: 12 }, (_, n) => ({ ...person, chat_id: n + 10, name: "Молчит " + n, waits: false, task: n + 1, need: "word" }));
    server({
      "/alerts": { items: [] }, "/api/measurements": { items: [] }, "/api/orders": { items: [] }, "/api/analytics/dashboard": stats,
      "/api/chats?undecided=true": { timezone: "Asia/Bishkek", more: false, items: [
        { ...person, chat_id: 2, name: "Без ответа", task: null, need: "answer" }, ...silent,
        { ...person, chat_id: 1, name: "Только что", task: null, need: "" }, // The bot is thinking. No alarm for that.
      ] },
    });
    await act(async () => root.render(<Dashboard initData={auth} />));
    expect(container.querySelector("h1")?.textContent).toBe("1 клиент ждёт ответа");
    expect(text()).toContain("Без замера: 1 клиент ждёт ответа, 12 клиентам пора написать. Список внизу.");
    const names = Array.from(container.querySelectorAll(".contact h3")).map((el) => el.textContent);
    expect(names.slice(0, 2)).toEqual(["Без ответа", "Молчит 0"]);
    expect(names).toHaveLength(10);
    expect(text()).toContain("Показаны первые 10, остальные по ссылке");
  });

  it("does not promise a calm day when it does not know who waits", async () => {
    server({ "/alerts": { items: [] }, "/api/measurements": { items: [] }, "/api/orders": { items: [] }, "/api/analytics/dashboard": stats });
    await act(async () => root.render(<Dashboard initData={auth} />));
    expect(container.querySelector("h1")?.textContent).toBe("Обзор");
    expect(text()).toContain("Не удалось загрузить контакты");
  });

  it("tells that the task is closed also when nobody is left in the list", async () => {
    let items = [{ ...person, stage: "order", stage_words: "заказ в работе", waits: false, task: 5, need: "word" }];
    server({ "/alerts": { items: [] }, "/api/measurements": { items: [] }, "/api/orders": { items: [] }, "/api/analytics/dashboard": stats,
      "/api/chats?undecided=true": () => ({ timezone: "Asia/Bishkek", more: false, items }) });
    await act(async () => root.render(<Dashboard initData={auth} />));
    items = [];
    await act(async () => button("Закрыть задачу").click());
    expect(container.querySelector(".notice")?.textContent).toBe("Задача закрыта.");
    expect(container.querySelector(".contact")).toBeNull();
  });

  it("keeps the page usable when every request fails", async () => {
    server({});
    await act(async () => root.render(<Dashboard initData={auth} />));
    const alerts = Array.from(container.querySelectorAll('[role="alert"]')).map((el) => el.textContent).join(" ");
    for (const part of ["замеры", "заказы", "контакты", "показатели"]) expect(alerts).toContain("Не удалось загрузить " + part);
    for (const claim of ["Срочных дел нет", "Назначенных замеров нет", "замеров впереди нет"]) expect(text()).not.toContain(claim);
    expect(container.querySelector('a[href="#measurements"]')).not.toBeNull();
    expect(container.querySelector('a[href="#gallery"]')).not.toBeNull();
  });
});

const person = {
  chat_id: 996700000101, name: "Айгерим", phone: "+996 700 000 101", address: "ул. Токтогула 112", colleague: false,
  last_at: "2026-12-24T09:30:00Z", waits: true, last_words: "а когда приедете?", stage: "open", stage_words: "есть расчёт, замера нет",
  order: "Раздвижная, 2 створки, 3 на 2,6 м. 1 170 $",
};
const said = { quote: "", note: "", voice: false, picture: false, images: [], audio: null };
const talk = {
  person, timezone: "Asia/Bishkek", messages: [
    { ...said, id: "1.0", at: "2026-12-23T09:30:00Z", side: "client", text: "Сколько стоит?", voice: true, audio: "a.ogg" },
    { ...said, id: "2.0", at: "2026-12-23T09:31:00Z", side: "company", text: "Так это может выглядеть у вас.", picture: true, images: ["x-1"] },
    { ...said, id: "3.0", at: "2026-12-24T09:30:00Z", side: "client", text: "а когда приедете?", quote: "Так это может", picture: true, note: "Чертёж." },
  ],
};
const type = (value: string) => act(() => {
  const input = container.querySelector("input")!;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
});

describe("Chats", () => {
  afterEach(() => { location.hash = ""; });

  it("finds a conversation by name, number or address and filters it", async () => {
    server({ "/api/chats": { timezone: "Asia/Bishkek", items: [
      person,
      { ...person, chat_id: 996555111222, name: "", phone: "+996 555 111 222", address: "", waits: false, stage: "visit", stage_words: "замер 29 декабря в 10:00" },
    ] } });
    await act(async () => root.render(<Chats initData={auth} />));
    const names = () => Array.from(container.querySelectorAll(".talk h2")).map((el) => el.textContent);
    expect(names()).toEqual(["Айгерим", "+996 555 111 222"]);
    expect(container.querySelector(".talk")?.getAttribute("href")).toBe("#chats/996700000101");
    expect(text()).toContain("ждёт ответа");
    act(() => button("Без замера").click());
    expect(names()).toEqual(["Айгерим"]);
    act(() => button("Все").click());
    type("555111");
    expect(names()).toEqual(["+996 555 111 222"]);
    type("токтогула");
    expect(names()).toEqual(["Айгерим"]);
    type("никого");
    expect(text()).toContain("Таких переписок нет");
  });

  it("opens the conversation from the link and closes back to the list", async () => {
    location.hash = "#chats/996700000101";
    const send = server({ "/api/chats/996700000101": talk, "/api/chats": { items: [person], timezone: "Asia/Bishkek" } });
    await act(async () => root.render(<Chats initData={auth} />));
    const dialog = container.querySelector("dialog")!;
    expect(dialog.open).toBe(true);
    expect(Array.from(dialog.querySelectorAll(".chat-bubble")).map((el) => el.classList.contains("is-ours"))).toEqual([false, true, false]);
    expect(dialog.querySelectorAll("section h3")).toHaveLength(2);
    for (const part of ["15:30", "Голосовое, записано словами", "Бот увидел: Чертёж.", "Файл не сохранился", "1 170 $"]) expect(dialog.textContent).toContain(part);
    expect(send.mock.calls.some(([url]) => url.includes(".ogg"))).toBe(false); // Heard only when asked for.
    await act(async () => button("Послушать").click());
    expect(send.mock.calls.some(([url]) => url.endsWith("/api/chats/996700000101/media/a.ogg"))).toBe(true);
    await act(async () => button("Закрыть").click());
    expect(location.hash).toBe("#chats");
    expect(container.querySelector("dialog")).toBeNull();
  });
});

describe("clients without a visit", () => {
  const master = `x.${btoa(JSON.stringify({ role: "master" }))}.x`;
  const silent = { ...person, chat_id: 996555111222, name: "", phone: "+996 555 111 222", waits: false, order: "", stage_words: "расчёта ещё нет", task: 77, need: "word" };
  const page = <ChatHost initData={auth}><Orders initData={auth} /></ChatHost>;
  const routes = {
    "/api/chats/996700000101": talk, "/api/orders": { items: [order, { ...order, request_id: "c3", preview: undefined }] },
    "/api/chats?undecided=true": { items: [person, silent], more: false, timezone: "Asia/Bishkek" },
  };
  beforeEach(() => vi.stubGlobal("localStorage", { getItem: () => null, setItem() {}, removeItem() {} }));
  afterEach(() => { location.hash = ""; });

  it("opens the conversation from an order, also from one without a picture", async () => {
    server(routes);
    await act(async () => root.render(page));
    act(() => container.querySelectorAll<HTMLButtonElement>(".order-top").forEach((row) => row.click()));
    const links = [...container.querySelectorAll(".order-more .links")].map((el) => [...el.children].map((one) => one.textContent));
    expect(links).toEqual([["Страница клиента", "WhatsApp", "Переписка"], ["Переписка"]]);
    await act(async () => button("Переписка").click());
    expect(container.querySelector("dialog")?.textContent).toContain("Сколько стоит?");
  });

  it("are a list of contacts beside the orders", async () => {
    server(routes);
    await act(async () => root.render(page));
    expect(button("Текущие").getAttribute("aria-pressed")).toBe("true");
    expect(button("Без замера").textContent).toBe("Без замера 2");
    act(() => button("Без замера").click());
    expect(location.hash).toBe("#orders/undecided"); // It stays after a reload.
    const rows = [...container.querySelectorAll(".contact")];
    expect(rows.map((row) => row.querySelector("h3")?.textContent)).toEqual(["Айгерим", "+996 555 111 222"]);
    for (const part of ["+996 700 000 101", "есть расчёт, замера нет", "Ждёт ответа", "1 170 $", "а когда приедете?"]) expect(rows[0].textContent).toContain(part);
    expect([...rows[1].querySelectorAll("a")].map((link) => link.getAttribute("href"))).toEqual(["tel:+996555111222", "https://wa.me/996555111222"]);
    expect(rows.map((row) => [...row.querySelectorAll(".acts > *")].map((el) => el.textContent))).toEqual(
      [["Открыть WhatsApp", "Переписка"], ["Открыть WhatsApp", "Переписка", "Закрыть задачу"]]);
    await act(async () => rows[0].querySelector("button")!.click());
    expect(container.querySelector("dialog")?.textContent).toContain("Сколько стоит?");
  });

  it("lose the reminder, but not the client, when the task is closed", async () => {
    let task: number | null = 77;
    const send = server({ ...routes, "/api/chats?undecided=true": () => ({ items: [{ ...silent, task }], more: false, timezone: "Asia/Bishkek" }) });
    location.hash = "#orders/undecided";
    await act(async () => root.render(page));
    expect(text()).toContain("Пора написать");
    task = null;
    await act(async () => button("Закрыть задачу").click());
    expect(send).toHaveBeenCalledWith("/api/measurements/followups/77/dismiss", expect.objectContaining({ method: "POST" }));
    expect(text()).toContain("Задача закрыта");
    expect(text()).not.toContain("Пора написать");
    expect(container.querySelectorAll(".contact")).toHaveLength(1);
  });

  it("open from a link, and the menu leads back to the orders", async () => {
    location.hash = "#orders/undecided";
    server({ ...routes, "/api/chats?undecided=true": { items: [], more: false, timezone: "Asia/Bishkek" } });
    await act(async () => root.render(page));
    expect(text()).toContain("Таких клиентов нет");
    await act(async () => { location.hash = "#orders"; window.dispatchEvent(new Event("hashchange")); });
    expect(button("Текущие").getAttribute("aria-pressed")).toBe("true");
  });

  it("leave the list as soon as an order is agreed, and come back with it", async () => {
    let status = "new";
    server({ "/api/orders": () => ({ items: [{ ...order, status }] }),
      "/api/chats?undecided=true": () => ({ items: status === "new" ? [person] : [], more: false, timezone: "Asia/Bishkek" }) });
    await act(async () => root.render(page));
    act(() => container.querySelector<HTMLButtonElement>(".order-top")!.click());
    for (const [label, next, left] of [["Заказ согласован", "confirmed", 0], ["Вернуть в расчёт", "new", 1]] as const) {
      status = next;
      await act(async () => button(label).click());
      expect(button("Без замера").textContent).toBe("Без замера " + left);
    }
  });

  it("come into the overview when their visit is cancelled there", async () => {
    let status = "scheduled";
    server({ "/alerts": { items: [] }, "/followups": { items: [] }, "/api/orders": { items: [] }, "/api/analytics/dashboard": {},
      "/api/measurements": () => ({ timezone: "Asia/Bishkek", items: [{ id: 1, scheduled_time: new Date(Date.now() + 50 * hour).toISOString(), status, address: "А" }] }),
      "/api/chats?undecided=true": () => ({ items: status === "cancelled" ? [person] : [], more: false, timezone: "Asia/Bishkek" }) });
    await act(async () => root.render(<Dashboard initData={auth} />));
    expect(text()).not.toContain("Пока без замера");
    act(() => button("Отменить замер").click());
    act(() => {
      const input = container.querySelector("input")!;
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, "Заболел");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    status = "cancelled";
    await act(async () => button("Отменить и сообщить").click());
    expect(text()).toContain("Пока без замера");
    expect(container.querySelector(".contact h3")?.textContent).toBe("Айгерим");
  });

  it("do not hide the orders when they fail to load", async () => {
    server({ "/api/orders": { items: [order] } });
    await act(async () => root.render(page));
    expect(text()).toContain("Раздвижная, 2 створки");
    expect(button("Без замера").textContent).toBe("Без замера —");
    act(() => button("Без замера").click());
    expect(container.querySelector('[role="alert"]')?.textContent).toContain("Не удалось загрузить контакты");
    expect(text()).not.toContain("Таких клиентов нет");
  });

  it("are for the owner only: a master is not even asked for them", async () => {
    vi.stubGlobal("localStorage", { getItem: () => master, setItem() {}, removeItem() {} });
    location.hash = "#orders/undecided";
    const send = server(routes);
    await act(async () => root.render(page));
    act(() => container.querySelector<HTMLButtonElement>(".order-top")!.click());
    expect(text()).toContain("Страница клиента");
    expect(text()).not.toContain("Переписка");
    expect(text()).not.toContain("Без замера");
    expect(send.mock.calls.every(([url]) => !url.includes("/api/chats"))).toBe(true);
  });
});

describe("an open conversation", () => {
  let hidden = false;
  const more = (n: number) => ({ ...said, id: `9.${n}`, at: "2026-12-24T09:40:00Z", side: "client", text: `Новое ${n}` });
  const wait = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  const list = () => container.querySelector<HTMLElement>(".chat-list")!;
  let messages: unknown[];
  let down: boolean;
  let send: ReturnType<typeof vi.fn<(url: string) => Promise<Response>>>;

  beforeEach(async () => {
    vi.useFakeTimers();
    hidden = false;
    down = false;
    messages = [...talk.messages];
    vi.spyOn(document, "hidden", "get").mockImplementation(() => hidden);
    send = vi.fn(async (url: string) => {
      if (down) throw new TypeError("Failed to fetch");
      const mark = "m" + messages.length;
      return Response.json(new URL(url, "http://x").searchParams.get("seen") === mark ? { same: true } : { ...talk, messages, mark });
    });
    vi.stubGlobal("fetch", send);
    await act(async () => root.render(<Conversation base="/api/chats/996700000101" initData={auth} onClose={() => {}} />));
  });
  afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

  it("goes on by itself, and asks for the whole only when something is new", async () => {
    const bubble = container.querySelector(".chat-bubble");
    await wait(4000);
    expect(send.mock.calls.map(([url]) => url)).toEqual(["/api/chats/996700000101", "/api/chats/996700000101?seen=m3"]);
    expect(container.querySelectorAll(".chat-bubble")).toHaveLength(3);
    messages.push(more(1));
    await wait(4000);
    expect(list().textContent).toContain("Новое 1");
    expect(container.querySelector(".chat-bubble")).toBe(bubble); // What he reads is not drawn anew.
    expect(container.querySelector(".chat-news button")).toBeNull(); // He is at the end and sees it.
    await wait(4000);
    expect(send.mock.lastCall?.[0]).toBe("/api/chats/996700000101?seen=m4");
  });

  it("does not pull him away from old words, a button leads to the new ones", async () => {
    Object.defineProperties(list(), { scrollHeight: { value: 2000 }, clientHeight: { value: 500 } });
    act(() => { list().scrollTop = 300; list().dispatchEvent(new Event("scroll", { bubbles: true })); });
    messages.push(more(1));
    await wait(4000);
    messages.push(more(2));
    await wait(4000);
    expect(list().scrollTop).toBe(300);
    expect(container.querySelector(".chat-news")?.textContent).toBe("2 новых сообщения");
    act(() => { container.querySelector<HTMLButtonElement>(".chat-news button")!.click(); list().dispatchEvent(new Event("scroll", { bubbles: true })); });
    expect(list().scrollTop).toBe(2000);
    expect(container.querySelector(".chat-news")?.textContent).toBe("");
  });

  it("rests while the page is out of sight and is up to date the moment he is back", async () => {
    hidden = true;
    await wait(60000);
    expect(send).toHaveBeenCalledTimes(1);
    messages.push(more(1));
    hidden = false;
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); await vi.advanceTimersByTimeAsync(0); });
    expect(list().textContent).toContain("Новое 1");
    await wait(4000);
    expect(send).toHaveBeenCalledTimes(3); // Returning did not start a second row of questions.
  });

  it("says nothing of one lost answer, but tells when the connection is gone, and recovers", async () => {
    down = true;
    await wait(8000);
    expect(container.querySelector('[role="alert"]')).toBeNull();
    await wait(16000);
    expect(container.querySelector('[role="alert"]')?.textContent).toContain("Новые сообщения не загружаются");
    expect(list().textContent).toContain("Сколько стоит?");
    down = false;
    messages.push(more(1));
    await wait(4000);
    expect(container.querySelector('[role="alert"]')).toBeNull();
    expect(list().textContent).toContain("Новое 1");
  });

  it("does not call it silence of the server when he was away himself", async () => {
    hidden = true;
    await wait(3600000);
    hidden = false;
    down = true;
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); await vi.advanceTimersByTimeAsync(0); });
    expect(container.querySelector('[role="alert"]')).toBeNull();
  });

  it("tells when requests hang, and goes on as soon as one is answered", async () => {
    let hangs = true;
    const answer = send.getMockImplementation()!;
    send.mockImplementation((url: string) => (hangs ? new Promise(() => {}) : answer(url)));
    messages.push(more(1));
    await wait(35000);
    expect(container.querySelector('[role="alert"]')?.textContent).toContain("Новые сообщения не загружаются");
    hangs = false;
    await wait(35000);
    expect(container.querySelector('[role="alert"]')).toBeNull();
    expect(list().textContent).toContain("Новое 1");
  });

  it("gets new words also when the whole conversation needs 40 seconds", async () => {
    const answer = send.getMockImplementation()!;
    send.mockImplementation(async (url: string) => {
      const reply = await answer(url);
      if (!("same" in await reply.clone().json())) await new Promise((ready) => setTimeout(ready, 40000));
      return reply;
    });
    messages.push(more(1));
    await wait(36000);
    expect(container.querySelector('[role="alert"]')?.textContent).toContain("не загружаются");
    await wait(10000);
    expect(list().textContent).toContain("Новое 1");
    expect(container.querySelector('[role="alert"]')).toBeNull();
  });

  it("waits for a slow first answer instead of throwing it away", async () => {
    const answer = send.getMockImplementation()!;
    send.mockImplementation((url: string) => new Promise((ready) => setTimeout(() => ready(answer(url)), 25000)));
    await act(async () => root.render(<Conversation key="again" base="/api/chats/996700000101" initData={auth} onClose={() => {}} />));
    send.mockClear();
    await wait(24000);
    expect(send).not.toHaveBeenCalled();
    await wait(2000);
    expect(container.querySelectorAll(".chat-bubble")).toHaveLength(3);
  });

  it("counts an answer to several messages in a row, which become one", async () => {
    messages = [...talk.messages, more(1), { ...more(2), at: "2026-12-24T09:41:00Z" }, { ...more(3), at: "2026-12-24T09:42:00Z" }];
    await wait(4000);
    Object.defineProperties(list(), { scrollHeight: { value: 2000 }, clientHeight: { value: 500 } });
    act(() => { list().scrollTop = 300; list().dispatchEvent(new Event("scroll", { bubbles: true })); });
    messages = [...talk.messages, { ...more(1), id: "20.0", text: "Новое 1\nНовое 2\nНовое 3" }, { ...more(4), id: "21.0", side: "company", at: "2026-12-24T09:43:00Z" }];
    await wait(4000);
    expect(container.querySelector(".chat-news")?.textContent).toBe("1 новое сообщение");
  });

  it("lets a voice play on when the bot has answered it", async () => {
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL() {} }));
    const voice = { ...more(1), voice: true, audio: "v.ogg" };
    const answer = send.getMockImplementation()!;
    send.mockImplementation((url: string) => (url.includes("/media/") ? Promise.resolve(new Response("x")) : answer(url)));
    messages.push({ ...voice, id: "-5.0" });
    await wait(4000);
    await act(async () => { [...container.querySelectorAll("button")].filter((el) => el.textContent === "Послушать").pop()!.click(); await vi.advanceTimersByTimeAsync(0); });
    const playing = container.querySelector("audio");
    expect(playing).not.toBeNull();
    messages = [...talk.messages, { ...voice, id: "30.0", text: "Когда приедете?" }, more(2)];
    await wait(4000);
    expect(list().textContent).toContain("Новое 2");
    expect(container.querySelector("audio")).toBe(playing);
  });

  it("repeats the words of the server and stops when there is nothing to wait for", async () => {
    send.mockImplementation(async () => Response.json({ detail: "Переписки с этим клиентом нет." }, { status: 404 }));
    await act(async () => root.render(<Conversation key="none" base="/api/chats/996700000999" initData={auth} onClose={() => {}} />));
    send.mockClear();
    await wait(60000);
    expect(container.querySelector('[role="alert"]')?.textContent).toBe("Переписки с этим клиентом нет.");
    expect(send).not.toHaveBeenCalled();
  });

  it("stops asking when it is closed", async () => {
    act(() => root.render(<p />));
    await wait(60000);
    expect(send).toHaveBeenCalledTimes(1);
  });
});

describe("closing a conversation", () => {
  const open = async (hash: string) => {
    location.hash = hash;
    server({ "/api/chats/996700000101": talk, "/api/chats": { items: [person], more: false, timezone: "Asia/Bishkek" } });
    await act(async () => root.render(<Chats initData={auth} />));
  };

  it("goes one step back when it was opened from the list", async () => {
    const back = vi.spyOn(history, "back").mockImplementation(() => {});
    await open("#chats");
    await act(async () => { location.hash = "#chats/996700000101"; window.dispatchEvent(new Event("hashchange")); });
    expect(container.querySelector("dialog")).not.toBeNull();
    await act(async () => { const close = button("Закрыть"); close.click(); close.click(); });
    expect(back).toHaveBeenCalledOnce();
    expect(container.querySelector("dialog")).toBeNull();
    back.mockRestore();
  });

  it("does not happen when a mouse that selects text is released outside", async () => {
    await open("#chats/996700000101");
    const dialog = container.querySelector("dialog")!;
    const press = (on: Element) => act(async () => { on.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true })); });
    await press(dialog.querySelector(".chat-text")!);
    await act(async () => { dialog.dispatchEvent(new MouseEvent("click", { bubbles: true })); });
    expect(container.querySelector("dialog")).not.toBeNull();
    await press(dialog);
    await act(async () => { dialog.dispatchEvent(new MouseEvent("click", { bubbles: true })); });
    expect(container.querySelector("dialog")).toBeNull();
  });

  it("asks the server for people older than the list", async () => {
    location.hash = "#chats";
    const old = { ...person, chat_id: 996700000999, phone: "+996 700 000 999", name: "Старый клиент" };
    server({ "/api/chats?q=": { items: [old], more: false, timezone: "Asia/Bishkek" }, "/api/chats": { items: [person], more: true, timezone: "Asia/Bishkek" } });
    await act(async () => root.render(<Chats initData={auth} />));
    expect(container.textContent).toContain("Более старые найдёт поиск");
    const input = container.querySelector("input")!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, "старый");
      input.dispatchEvent(new Event("input", { bubbles: true }));
      await new Promise((done) => setTimeout(done, 350));
    });
    expect(container.textContent).toContain("Старый клиент");
  });
});

describe("the conversation of a visit", () => {
  it("is asked for by the visit, so a master can read it too", async () => {
    const send = server({ "/api/measurements/7/chat": talk });
    const visit = { id: 7, scheduled_time: new Date(Date.now() + hour).toISOString(), address: "Токтогула 1", status: "confirmed" };
    const page = (items: Measurement[]) => (
      <ChatHost initData={auth}><MeasurementCalendar items={items} zone="Asia/Bishkek" busy={false} decide={() => {}} initData={auth} /></ChatHost>
    );
    await act(async () => root.render(page([visit])));
    expect(send).not.toHaveBeenCalled();
    await act(async () => button("Переписка").click());
    expect(container.querySelector("dialog")?.textContent).toContain("Сколько стоит?");
    await act(async () => root.render(page([]))); // The visit was cancelled meanwhile. He goes on reading.
    expect(container.querySelector("dialog")?.textContent).toContain("Сколько стоит?");
    await act(async () => button("Закрыть").click());
    expect(container.querySelector("dialog")).toBeNull();
  });
});
