import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { apiGet, apiPost } from "./api/client";
import UpdateNotice from "./components/UpdateNotice";
import { checkBuild, isOutdated, resetBuild, startBuildWatch, whileWriting } from "./version";

const OLD = "index-old.js";
const NEW = "index-new.js";
const answer = (build?: string, body: unknown = { items: [] }, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: build ? { "X-Cabinet-Build": build } : {} });
const reload = vi.fn();

startBuildWatch();
beforeEach(() => {
  reload.mockReset();
  sessionStorage.clear();
  document.body.innerHTML = "";
  vi.spyOn(window.location, "reload").mockImplementation(reload);
  resetBuild(OLD);
});
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

/** The answer that never comes must not leave a test hanging. */
const settled = (work: Promise<unknown>) => Promise.race([work.then(() => "shown"), new Promise((r) => setTimeout(() => r("waits"), 20))]);

describe("a page that is older than the server", () => {
  it("reloads itself before it shows data that have moved", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer(NEW)));
    expect(await settled(apiGet("/api/pricing/prices", {}))).toBe("waits");
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("stays when the build is the same, unknown or not named", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer(OLD)));
    expect(await settled(apiGet("/api/orders", {}))).toBe("shown");
    vi.stubGlobal("fetch", vi.fn(async () => answer()));
    expect(await settled(apiGet("/api/orders", {}))).toBe("shown");
    resetBuild("");
    vi.stubGlobal("fetch", vi.fn(async () => answer(NEW)));
    expect(await settled(apiGet("/api/orders", {}))).toBe("shown");
    expect(reload).not.toHaveBeenCalled();
  });

  it("reloads once for one build, then only says it", async () => {
    expect(checkBuild(answer(NEW))).toBe(true);
    resetBuild(OLD);
    expect(checkBuild(answer(NEW))).toBe(false);
    expect(isOutdated()).toBe(true);
    resetBuild(OLD);
    expect(checkBuild(answer("index-next.js"))).toBe(true);
    expect(reload).toHaveBeenCalledTimes(2);
  });

  const goTo = (from: string, to: string) => window.dispatchEvent(
    Object.assign(new Event("hashchange"), { oldURL: "https://x.test/" + from, newURL: "https://x.test/" + to }));

  it("keeps what is typed or chosen until the section is left", () => {
    document.body.innerHTML = "<form><input id='name'><input id='price'><button type='button'>Белый</button></form><p>Текст</p>";
    const [name, price] = [...document.querySelectorAll("input")];
    document.querySelector("p")!.click();
    name.value = "Угловая";
    name.dispatchEvent(new Event("input", { bubbles: true }));
    // The last field is empty again, and an editor empties the field of a file by itself.
    price.dispatchEvent(new Event("input", { bubbles: true }));
    expect(checkBuild(answer(NEW))).toBe(false);
    goTo("#gallery", "#gallery/chat/1");
    expect(reload).not.toHaveBeenCalled();
    goTo("#gallery/chat/1", "#orders");
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("keeps a choice made with a button of a form", () => {
    document.body.innerHTML = "<form><button type='button'>Белый</button></form>";
    document.querySelector("button")!.click();
    expect(checkBuild(answer(NEW))).toBe(false);
  });

  it("holds every answer of the section and does not sign out while it reloads", async () => {
    localStorage.setItem("shermos.access_token", "t");
    const asked = vi.fn(async (_path: string) => answer(NEW, { detail: "" }, 401));
    vi.stubGlobal("fetch", asked);
    const both = await Promise.all([settled(apiGet("/api/a", { jwt: true })), settled(apiGet("/api/b", { jwt: true }))]);
    expect(both).toEqual(["waits", "waits"]);
    expect(asked.mock.calls.map(([path]) => path)).toEqual(["/api/a", "/api/b"]);
    expect([localStorage.getItem("shermos.access_token"), reload.mock.calls.length]).toEqual(["t", 1]);
    localStorage.clear();
  });

  it("does not cut off a save and shows its answer", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer(NEW, { ok: true })));
    expect(await settled(apiPost("/api/pricing/types", {}, {}))).toBe("shown");
    await whileWriting(async () => { expect(checkBuild(answer(NEW))).toBe(false); });
    expect(reload).not.toHaveBeenCalled();
    expect(checkBuild(answer(NEW))).toBe(true);
  });

  it("does not jump while the page is being read, and offers the reload", async () => {
    vi.useFakeTimers();
    const box = document.body.appendChild(document.createElement("div"));
    const root = createRoot(box);
    await act(async () => root.render(<UpdateNotice />));
    expect(box.textContent).toBe("");
    vi.advanceTimersByTime(60_000);
    await act(async () => { expect(checkBuild(answer(NEW))).toBe(false); });
    expect(box.textContent).toContain("Кабинет обновился");
    const confirm = vi.fn(() => false);
    vi.stubGlobal("confirm", confirm);
    await whileWriting(async () => { await act(async () => box.querySelector("button")!.click()); });
    expect([confirm.mock.calls.length, reload.mock.calls.length]).toEqual([1, 0]);
    await act(async () => box.querySelector("button")!.click());
    expect([confirm.mock.calls.length, reload.mock.calls.length]).toEqual([1, 1]);
    await act(async () => root.unmount());
  });

  it("asks the server when the phone shows the page again", async () => {
    const asked = vi.fn(async (_path: string) => answer(NEW));
    vi.stubGlobal("fetch", asked);
    document.dispatchEvent(new Event("visibilitychange"));
    await vi.waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
    expect(asked.mock.calls[0][0]).toBe("/health");
  });
});
