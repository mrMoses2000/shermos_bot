import { useEffect, useState } from "react";
import { apiGet, type ApiAuth } from "../api/client";
import { Icon } from "../components/Layout";
import Spinner from "../components/Spinner";

type Stats = {
  total_orders: number;
  total_revenue: number;
  orders_today: number;
  pending_measurements: number;
};

const shortcuts = [
  {
    id: "gallery",
    label: "Галерея работ",
    hint: "Загрузка и публикация фото готовых перегородок",
    tag: "Фото",
    featured: true,
  },
  {
    id: "pricing",
    label: "Цены и курс",
    hint: "Ставки в USD и курс сома",
    tag: null,
    featured: false,
  },
  {
    id: "materials",
    label: "Материалы",
    hint: "Цвет, тип стекла и наличие",
    tag: null,
    featured: false,
  },
] as const;

function PartitionBlueprint() {
  return (
    <svg
      className="cab-blueprint-svg"
      viewBox="0 0 320 184"
      fill="none"
      aria-hidden="true"
    >
      <defs>
        <linearGradient id="cabGlassPane" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stopColor="rgba(186, 206, 232, 0.14)" />
          <stop offset="48%" stopColor="rgba(186, 206, 232, 0.03)" />
          <stop offset="100%" stopColor="rgba(212, 149, 110, 0.07)" />
        </linearGradient>
        <linearGradient id="cabGlassSheen" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor="rgba(255, 255, 255, 0.12)" />
          <stop offset="100%" stopColor="rgba(255, 255, 255, 0)" />
        </linearGradient>
      </defs>

      {/* Architectural grid ticks */}
      <g stroke="rgba(186, 206, 232, 0.12)" strokeWidth="0.75">
        <line x1="20" y1="158" x2="300" y2="158" />
        <line x1="28" y1="22" x2="28" y2="162" strokeDasharray="3 4" />
        <line x1="292" y1="22" x2="292" y2="162" strokeDasharray="3 4" />
      </g>

      {/* Corner registration crosshairs */}
      <g stroke="rgba(212, 149, 110, 0.45)" strokeWidth="0.85">
        <path d="M16 20h8M20 16v8" />
        <path d="M296 20h8M300 16v8" />
      </g>

      {/* Top sliding rail track */}
      <rect
        x="42"
        y="30"
        width="236"
        height="7"
        rx="1.5"
        fill="rgba(212, 149, 110, 0.14)"
        stroke="rgba(212, 149, 110, 0.65)"
        strokeWidth="1"
      />
      {/* Rail mounting brackets */}
      <circle cx="62" cy="33.5" r="1.4" fill="rgba(255, 171, 120, 0.85)" />
      <circle cx="160" cy="33.5" r="1.4" fill="rgba(255, 171, 120, 0.85)" />
      <circle cx="258" cy="33.5" r="1.4" fill="rgba(255, 171, 120, 0.85)" />

      {/* Outer frame & floor threshold */}
      <rect
        x="42"
        y="37"
        width="236"
        height="118"
        stroke="rgba(186, 206, 232, 0.34)"
        strokeWidth="1.15"
      />

      {/* Left fixed pane */}
      <rect x="44" y="39" width="76" height="114" fill="url(#cabGlassPane)" />
      <polygon points="44,39 92,39 44,122" fill="url(#cabGlassSheen)" opacity="0.55" />
      <line x1="120" y1="37" x2="120" y2="155" stroke="rgba(186, 206, 232, 0.34)" strokeWidth="1" />

      {/* Center sliding leaf (offset forward with crisp overlap) */}
      <rect
        x="114"
        y="40"
        width="84"
        height="113"
        fill="url(#cabGlassPane)"
        stroke="rgba(212, 149, 110, 0.58)"
        strokeWidth="1.1"
      />
      <polygon points="114,40 162,40 114,132" fill="url(#cabGlassSheen)" opacity="0.45" />
      {/* Sliding leaf rollers */}
      <rect x="126" y="29" width="12" height="11" rx="2" fill="#101b2e" stroke="rgba(255, 171, 120, 0.85)" strokeWidth="1" />
      <rect x="174" y="29" width="12" height="11" rx="2" fill="#101b2e" stroke="rgba(255, 171, 120, 0.85)" strokeWidth="1" />
      {/* Vertical copper handle */}
      <line x1="186" y1="82" x2="186" y2="112" stroke="rgba(255, 171, 120, 0.9)" strokeWidth="2.1" strokeLinecap="round" />

      {/* Sliding motion indicator */}
      <g stroke="rgba(212, 149, 110, 0.62)" strokeWidth="1" strokeLinecap="round" strokeLinejoin="round">
        <line x1="138" y1="97" x2="168" y2="97" strokeDasharray="3 3" />
        <path d="M163 93l5 4-5 4" />
      </g>

      {/* Right fixed return pane */}
      <rect x="198" y="39" width="78" height="114" fill="url(#cabGlassPane)" />
      <polygon points="212,39 276,39 212,153" fill="url(#cabGlassSheen)" opacity="0.28" />
      <line x1="198" y1="37" x2="198" y2="155" stroke="rgba(186, 206, 232, 0.34)" strokeWidth="1" />

      {/* Side glazing clip details */}
      <rect x="40" y="62" width="5" height="9" rx="1" fill="rgba(212, 149, 110, 0.6)" />
      <rect x="40" y="128" width="5" height="9" rx="1" fill="rgba(212, 149, 110, 0.6)" />
      <rect x="275" y="62" width="5" height="9" rx="1" fill="rgba(212, 149, 110, 0.6)" />
      <rect x="275" y="128" width="5" height="9" rx="1" fill="rgba(212, 149, 110, 0.6)" />

      {/* Elevation dimension line */}
      <g stroke="rgba(186, 206, 232, 0.34)" strokeWidth="0.8">
        <line x1="42" y1="170" x2="278" y2="170" />
        <line x1="42" y1="164" x2="42" y2="175" />
        <line x1="120" y1="166" x2="120" y2="174" />
        <line x1="198" y1="166" x2="198" y2="174" />
        <line x1="278" y1="164" x2="278" y2="175" />
      </g>

      {/* Center vertical axis tick */}
      <line x1="160" y1="14" x2="160" y2="26" stroke="rgba(212, 149, 110, 0.4)" strokeWidth="0.85" />
    </svg>
  );
}

export default function Dashboard({ initData }: { initData: ApiAuth }) {
  const [stats, setStats] = useState<Stats | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let ignore = false;
    apiGet<Stats>("/api/analytics/dashboard", initData)
      .then((data) => {
        if (!ignore) setStats(data);
      })
      .catch(() => {
        if (!ignore) setFailed(true);
      });
    return () => {
      ignore = true;
    };
  }, [initData]);

  if (!stats && !failed) return <Spinner />;

  const todayLabel = new Date().toLocaleDateString("ru-RU", {
    weekday: "long",
    day: "numeric",
    month: "long",
    timeZone: "Asia/Bishkek",
  });

  return (
    <div className="cab-dashboard">
      <section className="cab-hero">
        <div className="cab-hero-copy">
          <p className="cab-hero-date">{todayLabel} · Бишкек</p>
          <h1 className="cab-hero-title">Обзор работы</h1>
          <div className="cab-hero-actions">
            <a href="#measurements" className="cab-btn-primary">
              <Icon id="measurements" />
              Календарь замеров
            </a>
            <a href="#gallery/add" className="cab-btn-ghost">
              <Icon id="gallery" />
              Загрузить фото
            </a>
          </div>
        </div>
        <div className="cab-hero-blueprint">
          <PartitionBlueprint />
        </div>
      </section>

      {failed && (
        <p role="alert" className="error-banner">
          Не удалось загрузить показатели. Обновите страницу.
        </p>
      )}

      {stats && (
        <section className="cab-section" aria-label="Показатели работы">
          <div className="cab-section-head">
            <h2 className="cab-section-title">Показатели</h2>
            <a href="#orders" className="cab-section-link">
              Все заказы →
            </a>
          </div>
          <div className="cab-metrics">
            <a href="#measurements" className="cab-metric cab-metric--today">
              <div className="cab-metric-top">
                <span className="cab-metric-label">Активные замеры</span>
                <span className="cab-metric-arrow" aria-hidden="true">→</span>
              </div>
              <strong className="cab-metric-value">{stats.pending_measurements}</strong>
              <span className="cab-metric-note">Новые и подтверждённые</span>
            </a>

            <a href="#orders" className="cab-metric cab-metric--today">
              <div className="cab-metric-top">
                <span className="cab-metric-label">Заказы сегодня</span>
                <span className="cab-metric-arrow" aria-hidden="true">→</span>
              </div>
              <strong className="cab-metric-value">{stats.orders_today}</strong>

            </a>

            <a href="#orders" className="cab-metric cab-metric--wide">
              <div className="cab-metric-top">
                <span className="cab-metric-label">Заказы за 30 дней</span>
                <span className="cab-metric-arrow" aria-hidden="true">→</span>
              </div>
              <strong className="cab-metric-value">{stats.total_orders}</strong>

            </a>

            <a href="#orders" className="cab-metric cab-metric--wide">
              <div className="cab-metric-top">
                <span className="cab-metric-label">Сумма расчётов</span>
                <span className="cab-metric-arrow" aria-hidden="true">→</span>
              </div>
              <strong className="cab-metric-value">
                {stats.total_revenue.toLocaleString("ru-RU")}{" "}
                <span className="cab-metric-unit">USD</span>
              </strong>
              <span className="cab-metric-note">Все заказы за 30 дней</span>
            </a>
          </div>
        </section>
      )}

      <section className="cab-section" aria-label="Каталог">
        <div className="cab-section-head">
          <h2 className="cab-section-title">Каталог</h2>
        </div>
        <div className="cab-quick-grid">
          {shortcuts.map(({ id, label, hint, tag, featured }) => (
            <a
              href={"#" + id}
              key={id}
              className={featured ? "cab-quick-card cab-quick-card--featured" : "cab-quick-card"}
            >
              <div className="cab-quick-top">
                <span className="cab-quick-icon">
                  <Icon id={id} />
                </span>
                {tag ? (
                  <span className="cab-quick-tag">{tag}</span>
                ) : (
                  <span className="cab-quick-arrow" aria-hidden="true">→</span>
                )}
              </div>
              <div className="cab-quick-body">
                <span className="cab-quick-title">{label}</span>
                <small className="cab-quick-hint">{hint}</small>
              </div>
            </a>
          ))}
        </div>
      </section>
    </div>
  );
}
