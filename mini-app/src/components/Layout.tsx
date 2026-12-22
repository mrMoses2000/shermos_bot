import type { ReactNode } from "react";
import DotMatrixBackground from "./DotMatrixBackground";

const nav: Array<{ id: string; label: string }> = [
  { id: "dashboard",    label: "Дашборд" },
  { id: "orders",       label: "Заказы" },
  { id: "clients",      label: "Клиенты" },
  { id: "measurements", label: "Замеры" },
  { id: "gallery",      label: "Галерея" },
  { id: "pricing",      label: "Цены" },
  { id: "materials",    label: "Материалы" },
  { id: "settings",     label: "Настройки" },
];

type Props = {
  master?: boolean;
  page: string;
  onPageChange: (page: string) => void;
  onLogout?: () => void;
  showLogout?: boolean;
  children: ReactNode;
};

export default function Layout({ master, page, onPageChange, onLogout, showLogout = false, children }: Props) {
  return (
    <div className="app-shell">
      <DotMatrixBackground />
      <header className="navbar">
        <div className="navbar-top">
          <div className="navbar-header">
            <span className="navbar-brand">Shermos</span>
            <span className="navbar-sub">CMS</span>
          </div>
          {showLogout ? (
            <button className="btn btn-secondary btn-sm" type="button" onClick={onLogout}>
              Выйти
            </button>
          ) : null}
        </div>
        <nav className="tabs" aria-label="Разделы CMS">
          {nav.filter(item => !master || ["orders","measurements"].includes(item.id)).map((item) => (
            <button
              key={item.id}
              className={`tab-button${item.id === page ? " is-active" : ""}`}
              onClick={() => onPageChange(item.id)}
              type="button"
            >
              {item.label}
            </button>
          ))}
        </nav>
      </header>
      <main className="content">{children}</main>
    </div>
  );
}
