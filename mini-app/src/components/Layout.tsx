import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import type { Page } from "../cms/App";
import "./Cabinet.css";

type NavItem = { id: Page; label: string; path: string };

const nav: NavItem[] = [
  { id: "dashboard", label: "Обзор", path: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z" },
  { id: "measurements", label: "Замеры", path: "M3 5h18v16H3zM7 3v4m10-4v4M3 10h18m-13 5h2m4 0h2" },
  { id: "orders", label: "Заказы", path: "M5 3h14v18H5zM9 8h6m-6 4h6m-6 4h3" },
  { id: "clients", label: "Клиенты", path: "M15 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0M4 21v-1a7 7 0 0 1 14 0v1m0-17q5 4 0 8m1 4q3 1 3 5" },
  { id: "pricing", label: "Цены", path: "M3 3h9l10 10-9 9L3 12zM9 8a1 1 0 1 1-2 0 1 1 0 1 1 2 0" },
  { id: "materials", label: "Материалы", path: "M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5" },
  { id: "gallery", label: "Галерея", path: "M3 4h18v16H3zM3 17l5-5 4 4 4-5 5 6M11 9a1 1 0 1 1-2 0 1 1 0 1 1 2 0" },
  { id: "settings", label: "Настройки", path: "M3 6h4m4 0h10M3 18h10m4 0h4M11 6a2 2 0 1 1-4 0 2 2 0 1 1 4 0m6 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0" },
];

const SIDEBAR_GROUPS: Array<{ title: string; ids: Page[] }> = [
  { title: "Работа", ids: ["dashboard", "measurements", "orders", "clients"] },
  { title: "Каталог", ids: ["pricing", "materials", "gallery"] },
  { title: "Система", ids: ["settings"] },
];

const OWNER_DOCK_IDS: Page[] = ["dashboard", "measurements", "orders", "gallery"];
const OWNER_MORE_IDS: Page[] = ["clients", "pricing", "materials", "settings"];

export function sections(master = false) {
  return nav.filter((item) => !master || ["orders", "measurements"].includes(item.id));
}

export function Icon({ id }: { id: Page }) {
  return (
    <svg
      width="20"
      height="20"
      viewBox="0 0 24 24"
      aria-hidden="true"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.65"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d={nav.find((item) => item.id === id)?.path} />
    </svg>
  );
}

function BrandMark() {
  return (
    <svg className="cab-brand-mark" width="26" height="26" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M3 3h18v18H3zM12 3v18M3 9h18" stroke="currentColor" strokeWidth="2.2" />
    </svg>
  );
}

function LogoutIcon() {
  return (
    <svg
      width="16"
      height="16"
      viewBox="0 0 24 24"
      aria-hidden="true"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.75"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M10 4H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h5M15 8l4 4-4 4M19 12H9" />
    </svg>
  );
}

function MoreIcon() {
  return (
    <svg
      width="19"
      height="19"
      viewBox="0 0 24 24"
      aria-hidden="true"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.75"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <circle cx="5" cy="12" r="1.4" fill="currentColor" stroke="none" />
      <circle cx="12" cy="12" r="1.4" fill="currentColor" stroke="none" />
      <circle cx="19" cy="12" r="1.4" fill="currentColor" stroke="none" />
    </svg>
  );
}

function CloseIcon() {
  return (
    <svg
      width="16"
      height="16"
      viewBox="0 0 24 24"
      aria-hidden="true"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
    >
      <path d="M6 6l12 12M18 6L6 18" />
    </svg>
  );
}

type Props = { master: boolean; page: Page; onLogout: () => void; children: ReactNode };

export default function Layout({ master, page, onLogout, children }: Props) {
  const [moreOpen, setMoreOpen] = useState(false);
  const moreButtonRef = useRef<HTMLButtonElement>(null);
  const firstMoreLinkRef = useRef<HTMLAnchorElement>(null);
  const mainRef = useRef<HTMLElement>(null);
  const wasMoreOpenRef = useRef(false);
  const moreMenuId = useId();
  const moreTitleId = useId();

  const visibleSections = sections(master);
  const byId = new Map(visibleSections.map((item) => [item.id, item]));
  const roleLabel = master ? "Мастер" : "Владелец";
  const homeHref = master ? "#measurements" : "#dashboard";

  const sidebarGroups = SIDEBAR_GROUPS.map((group) => ({
    title: group.title,
    items: group.ids.map((id) => byId.get(id)).filter((item): item is NavItem => Boolean(item)),
  })).filter((group) => group.items.length > 0);

  const dockItems = master
    ? visibleSections
    : OWNER_DOCK_IDS.map((id) => byId.get(id)).filter((item): item is NavItem => Boolean(item));

  const moreItems = master
    ? []
    : OWNER_MORE_IDS.map((id) => byId.get(id)).filter((item): item is NavItem => Boolean(item));

  const activeMoreItem = moreItems.find((item) => item.id === page) ?? null;
  const isMoreRouteActive = Boolean(activeMoreItem);

  const closeMore = (restoreFocus: boolean) => {
    setMoreOpen(false);
    if (restoreFocus) {
      moreButtonRef.current?.focus();
    }
  };

  useEffect(() => {
    setMoreOpen(false);
  }, [page, master]);

  useEffect(() => {
    if (moreOpen && !wasMoreOpenRef.current) {
      firstMoreLinkRef.current?.focus();
    }
    wasMoreOpenRef.current = moreOpen;
  }, [moreOpen]);

  useEffect(() => {
    if (!moreOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        setMoreOpen(false);
        moreButtonRef.current?.focus();
      }
    };
    document.addEventListener("keydown", onKeyDown);

    const onResize = () => {
      if (window.innerWidth > 820) {
        setMoreOpen(false);
      }
    };
    window.addEventListener("resize", onResize);

    return () => {
      document.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("resize", onResize);
    };
  }, [moreOpen]);

  return (
    <div className="app-shell cab-shell">
      <button
        type="button"
        className="cab-skip-link"
        onClick={() => mainRef.current?.focus()}
      >
        Перейти к содержимому
      </button>

      <header className="cab-mobile-header">
        <a href={homeHref} className="cab-brand">
          <BrandMark />
          <div className="cab-brand-text">
            <span className="cab-brand-name">Мир Стекла</span>
            <small className="cab-brand-role">{roleLabel} · Бишкек</small>
          </div>
        </a>
        <button className="cab-mobile-logout" type="button" onClick={onLogout}>
          <LogoutIcon />
          <span>Выйти</span>
        </button>
      </header>

      <aside className="cab-sidebar">
        <div className="cab-sidebar-head">
          <a href={homeHref} className="cab-brand">
            <BrandMark />
            <div className="cab-brand-text">
              <span className="cab-brand-name">Мир Стекла</span>
              <small className="cab-brand-role">{roleLabel} · Бишкек</small>
            </div>
          </a>
        </div>

        <nav className="cab-sidebar-nav" aria-label="Разделы кабинета">
          {sidebarGroups.map((group) => (
            <div className="cab-nav-group" key={group.title}>
              <div className="cab-nav-group-label">{group.title}</div>
              {group.items.map(({ id, label }) => (
                <a
                  key={id}
                  href={"#" + id}
                  className="cab-nav-link"
                  aria-current={page === id ? "page" : undefined}
                >
                  <Icon id={id} />
                  <span>{label}</span>
                </a>
              ))}
            </div>
          ))}
        </nav>

        <div className="cab-sidebar-foot">
          <button className="cab-logout-btn" type="button" onClick={onLogout}>
            <LogoutIcon />
            <span>Выйти</span>
          </button>
        </div>
      </aside>

      <main ref={mainRef} tabIndex={-1} className="content cab-content">
        {children}
      </main>

      <nav
        className={master ? "cab-dock is-master" : "cab-dock"}
        aria-label="Основная навигация"
      >
        {dockItems.map(({ id, label }) => (
          <a
            key={id}
            href={"#" + id}
            className="cab-dock-item"
            aria-current={page === id ? "page" : undefined}
          >
            <Icon id={id} />
            <span className="cab-dock-label">{label}</span>
          </a>
        ))}

        {!master && (
          <button
            ref={moreButtonRef}
            type="button"
            className={isMoreRouteActive ? "cab-dock-item is-active" : "cab-dock-item"}
            aria-expanded={moreOpen}
            aria-controls={moreMenuId}
            aria-current={isMoreRouteActive ? "true" : undefined}
            data-active={isMoreRouteActive ? "true" : undefined}
            title={activeMoreItem ? `Ещё — ${activeMoreItem.label}` : "Ещё"}
            onClick={() => setMoreOpen((open) => !open)}
          >
            <MoreIcon />
            {isMoreRouteActive && <span className="cab-dock-dot" aria-hidden="true" />}
            <span className="cab-dock-label">Ещё</span>
          </button>
        )}
      </nav>

      {!master && moreOpen && (
        <>
          <div
            className="cab-more-backdrop"
            aria-hidden="true"
            onClick={() => closeMore(true)}
          />
          <div
            id={moreMenuId}
            className="cab-more-sheet"
            role="dialog"
            aria-modal="false"
            aria-labelledby={moreTitleId}
          >
            <div className="cab-more-head">
              <span id={moreTitleId} className="cab-more-title">
                Ещё разделы
              </span>
              <button
                type="button"
                className="cab-more-close"
                aria-label="Закрыть меню"
                onClick={() => closeMore(true)}
              >
                <CloseIcon />
              </button>
            </div>
            <nav className="cab-more-grid" aria-label="Дополнительные разделы">
              {moreItems.map(({ id, label }, index) => (
                <a
                  key={id}
                  ref={index === 0 ? firstMoreLinkRef : undefined}
                  href={"#" + id}
                  className="cab-more-link"
                  aria-current={page === id ? "page" : undefined}
                  onClick={() => closeMore(false)}
                >
                  <Icon id={id} />
                  <span>{label}</span>
                </a>
              ))}
            </nav>
          </div>
        </>
      )}
    </div>
  );
}
