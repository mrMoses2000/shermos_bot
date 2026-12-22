import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Layout, { sections } from "./Layout";
import Dashboard from "../pages/Dashboard";
import type { Page } from "../cms/App";

let container: HTMLDivElement;
let root: Root;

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

function renderLayout(page: Page, master = false, onLogout = vi.fn()) {
  act(() => {
    root.render(
      <Layout master={master} page={page} onLogout={onLogout}>
        <div>Контент страницы</div>
      </Layout>
    );
  });
  return { onLogout };
}

function getDock() {
  return container.querySelector('nav[aria-label="Основная навигация"]')!;
}

function getSidebarNav() {
  return container.querySelector('nav[aria-label="Разделы кабинета"]')!;
}

function getMoreButton() {
  return getDock().querySelector("button")!;
}

function getMoreSheet() {
  return container.querySelector<HTMLElement>(".cab-more-sheet");
}

describe("Layout navigation", () => {
  it("preserves exact section order for owner and master", () => {
    expect(sections(false).map((s) => s.id)).toEqual([
      "dashboard",
      "measurements",
      "orders",
      "clients",
      "pricing",
      "materials",
      "gallery",
      "settings",
    ]);
    expect(sections(true).map((s) => s.id)).toEqual(["measurements", "orders"]);
  });

  it("renders grouped owner sidebar and 4-item mobile dock with expandable Ещё trigger", () => {
    renderLayout("dashboard", false);

    const groupLabels = Array.from(
      getSidebarNav().querySelectorAll(".cab-nav-group-label")
    ).map((el) => el.textContent);
    expect(groupLabels).toEqual(["Работа", "Каталог", "Система"]);

    const dockLinks = Array.from(getDock().querySelectorAll("a"));
    expect(dockLinks.map((a) => a.textContent?.trim())).toEqual([
      "Обзор",
      "Замеры",
      "Заказы",
      "Галерея",
    ]);
    expect(dockLinks.map((a) => a.getAttribute("href"))).toEqual([
      "#dashboard",
      "#measurements",
      "#orders",
      "#gallery",
    ]);
    expect(dockLinks[0].getAttribute("aria-current")).toBe("page");

    const moreBtn = getMoreButton();
    expect(moreBtn.textContent?.trim()).toBe("Ещё");
    expect(moreBtn.getAttribute("aria-expanded")).toBe("false");
    expect(moreBtn.getAttribute("data-active")).toBeNull();
    expect(getMoreSheet()).toBeNull();
  });

  it("opens the Ещё menu with 4 remaining routes and moves focus to the first link", () => {
    renderLayout("dashboard", false);

    const moreBtn = getMoreButton();
    act(() => {
      moreBtn.click();
    });

    expect(moreBtn.getAttribute("aria-expanded")).toBe("true");
    const sheet = getMoreSheet();
    expect(sheet).not.toBeNull();
    expect(moreBtn.getAttribute("aria-controls")).toBe(sheet!.id);

    const links = Array.from(sheet!.querySelectorAll("a"));
    expect(links.map((a) => a.textContent?.trim())).toEqual([
      "Клиенты",
      "Цены",
      "Материалы",
      "Настройки",
    ]);
    expect(links.map((a) => a.getAttribute("href"))).toEqual([
      "#clients",
      "#pricing",
      "#materials",
      "#settings",
    ]);
    expect(document.activeElement).toBe(links[0]);
  });

  it("closes Ещё menu on Escape and returns focus to the Ещё trigger", () => {
    renderLayout("dashboard", false);

    const moreBtn = getMoreButton();
    act(() => {
      moreBtn.click();
    });
    expect(getMoreSheet()).not.toBeNull();

    act(() => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });

    expect(getMoreSheet()).toBeNull();
    expect(moreBtn.getAttribute("aria-expanded")).toBe("false");
    expect(document.activeElement).toBe(moreBtn);
  });

  it("closes Ещё menu when clicking a route link inside it", () => {
    renderLayout("dashboard", false);

    act(() => {
      getMoreButton().click();
    });
    const pricingLink = getMoreSheet()!.querySelector('a[href="#pricing"]') as HTMLAnchorElement;
    expect(pricingLink).not.toBeNull();

    act(() => {
      pricingLink.click();
    });

    expect(getMoreSheet()).toBeNull();
    expect(getMoreButton().getAttribute("aria-expanded")).toBe("false");
  });

  it("closes Ещё menu when clicking backdrop or close button and restores focus", () => {
    renderLayout("dashboard", false);

    const moreBtn = getMoreButton();
    act(() => {
      moreBtn.click();
    });
    const backdrop = container.querySelector<HTMLElement>(".cab-more-backdrop")!;
    act(() => {
      backdrop.click();
    });
    expect(getMoreSheet()).toBeNull();
    expect(document.activeElement).toBe(moreBtn);

    act(() => {
      moreBtn.click();
    });
    const closeBtn = container.querySelector<HTMLButtonElement>('button[aria-label="Закрыть меню"]')!;
    act(() => {
      closeBtn.click();
    });
    expect(getMoreSheet()).toBeNull();
    expect(document.activeElement).toBe(moreBtn);
  });

  it("closes Ещё menu when active page prop changes", () => {
    renderLayout("dashboard", false);
    act(() => {
      getMoreButton().click();
    });
    expect(getMoreSheet()).not.toBeNull();

    renderLayout("orders", false);
    expect(getMoreSheet()).toBeNull();
    expect(getMoreButton().getAttribute("aria-expanded")).toBe("false");
  });

  it("highlights Ещё trigger when current page is one of the 4 secondary routes", () => {
    for (const page of ["clients", "pricing", "materials", "settings"] as const) {
      renderLayout(page, false);
      const moreBtn = getMoreButton();
      expect(moreBtn.getAttribute("data-active")).toBe("true");
      expect(moreBtn.getAttribute("aria-current")).toBe("true");
      expect(moreBtn.classList.contains("is-active")).toBe(true);

      act(() => {
        moreBtn.click();
      });
      const activeSheetLink = getMoreSheet()!.querySelector('a[aria-current="page"]');
      expect(activeSheetLink?.getAttribute("href")).toBe("#" + page);
    }
  });

  it("restricts master layout to Замеры and Заказы with no Ещё menu", () => {
    renderLayout("measurements", true);

    expect(container.querySelector(".cab-brand-role")?.textContent).toContain("Мастер");

    const sidebarLinks = Array.from(getSidebarNav().querySelectorAll("a"));
    expect(sidebarLinks.map((a) => a.getAttribute("href"))).toEqual([
      "#measurements",
      "#orders",
    ]);

    const dockLinks = Array.from(getDock().querySelectorAll("a"));
    expect(dockLinks.map((a) => a.textContent?.trim())).toEqual(["Замеры", "Заказы"]);
    expect(getDock().querySelector("button")).toBeNull();
    expect(getMoreSheet()).toBeNull();
  });

  it("invokes onLogout from both mobile header and sidebar logout buttons", () => {
    const onLogout = vi.fn();
    renderLayout("dashboard", false, onLogout);

    const mobileLogout = container.querySelector<HTMLButtonElement>(".cab-mobile-logout")!;
    const sidebarLogout = container.querySelector<HTMLButtonElement>(".cab-logout-btn")!;

    act(() => {
      mobileLogout.click();
      sidebarLogout.click();
    });

    expect(onLogout).toHaveBeenCalledTimes(2);
  });
});

describe("Dashboard overview", () => {
  it("renders real metrics, calendar and gallery upload links, and inline blueprint SVG", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        Response.json({
          total_orders: 18,
          total_revenue: 12450,
          orders_today: 3,
          pending_measurements: 5,
        })
      )
    );

    await act(async () => {
      root.render(<Dashboard initData={{ jwt: true }} />);
      await flushAsync();
    });

    const text = container.textContent ?? "";
    expect(text).toContain("Обзор работы");
    expect(text).toContain("Календарь замеров");
    expect(container.querySelector('a[href="#gallery/add"]')?.textContent).toContain("Загрузить фото");
    expect(text).toContain("Активные замеры");
    expect(text).toContain("Заказы сегодня");
    expect(text).toContain("Заказы за 30 дней");
    expect(text).toMatch(/12\s450 USD/);
    expect(text).toContain("Галерея работ");
    expect(container.querySelector('a[href="#measurements"]')).not.toBeNull();
    expect(container.querySelector('a[href="#gallery"]')).not.toBeNull();
    expect(container.querySelector(".cab-blueprint-svg")).not.toBeNull();
    expect(container.querySelector("img")).toBeNull();
  });

  it("shows alert when dashboard stats fail while keeping navigation actions available", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Response.json({ detail: "fail" }, { status: 500 }))
    );

    await act(async () => {
      root.render(<Dashboard initData={{ jwt: true }} />);
      await flushAsync();
    });

    expect(container.querySelector('[role="alert"]')?.textContent).toContain(
      "Не удалось загрузить показатели"
    );
    expect(container.querySelector('a[href="#measurements"]')).not.toBeNull();
    expect(container.querySelector('a[href="#gallery"]')).not.toBeNull();
  });
});
