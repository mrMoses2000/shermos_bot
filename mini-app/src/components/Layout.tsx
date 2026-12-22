import type { ReactNode } from "react";
import type { Page } from "../cms/App";

const nav: Array<{ id: Page; label: string; path: string }> = [
  { id: "dashboard", label: "Обзор", path: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z" },
  { id: "measurements", label: "Замеры", path: "M3 5h18v16H3zM7 3v4m10-4v4M3 10h18m-13 5h2m4 0h2" },
  { id: "orders", label: "Заказы", path: "M5 3h14v18H5zM9 8h6m-6 4h6m-6 4h3" },
  { id: "clients", label: "Клиенты", path: "M15 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0M4 21v-1a7 5 0 0 1 14 0v1m0-17q5 4 0 8m1 4q3 1 3 5" },
  { id: "pricing", label: "Цены", path: "M3 3h9l10 10-9 9L3 12zM9 8a1 1 0 1 1-2 0 1 1 0 1 1 2 0" },
  { id: "materials", label: "Материалы", path: "M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5" },
  { id: "gallery", label: "Галерея", path: "M3 4h18v16H3zM3 17l5-5 4 4 4-5 5 6M11 9a1 1 0 1 1-2 0 1 1 0 1 1 2 0" },
  { id: "settings", label: "Настройки", path: "M3 6h4m4 0h10M3 18h10m4 0h4M11 6a2 2 0 1 1-4 0 2 2 0 1 1 4 0m6 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0" },
];

export function sections(master = false) {
  return nav.filter(item => !master || ["orders", "measurements"].includes(item.id));
}

export function Icon({ id }: {id: Page}) {
  return <svg width="21" height="21" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round">
    <path d={nav.find(item => item.id === id)?.path}/>
  </svg>;
}

type Props = {master: boolean; page: Page; onLogout: () => void; children: ReactNode};

export default function Layout({ master, page, onLogout, children }: Props) {
  return (
    <div className="app-shell">
      <header className="navbar">
        <div className="navbar-top">
          <div className="navbar-header">
            <svg aria-hidden="true" width="32" height="35" viewBox="0 0 30 32" fill="none" stroke="var(--accent)" strokeWidth="1.6">
              <path d="M2 29V3h17v26zM11 3v26M2 15h17M22 4l6 3v18l-6 3z"/>
            </svg>
            <div>Мир Стекла<small>{master ? "Мастер" : "Владелец"} · Бишкек</small></div>
          </div>
          <button className="btn btn-secondary btn-sm" type="button" onClick={onLogout}>Выйти</button>
        </div>
        <nav className="tabs" aria-label="Разделы кабинета">
          {sections(master).map(({ id, label }) => (
            <a key={id} href={"#" + id} aria-current={page === id ? "page" : undefined}>
              <Icon id={id}/>{label}
            </a>
          ))}
        </nav>
      </header>
      <main className="content">{children}</main>
    </div>
  );
}
