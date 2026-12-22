import { useEffect, useState } from "react";
import { ApiError, apiGet, apiPost, type ApiAuth } from "../api/client";
import "./MeasurementAlerts.css";

export type MeasurementAlertKind =
  | "client_cancelled"
  | "address_requested"
  | "proposal_declined";

export type MeasurementAlert = {
  id: number;
  measurement_id: number;
  kind: MeasurementAlertKind;
  scheduled_time: string;
  created_at: string;
  escalated_at: string | null;
};

type AlertCopy = {
  title: string;
  badge: string;
  badgeClass: string;
  cardModifier: string;
  instruction: string;
};

const ALERT_COPY: Record<MeasurementAlertKind, AlertCopy> = {
  client_cancelled: {
    title: "Клиент отменил замер",
    badge: "Отмена клиентом",
    badgeClass: "badge badge-error",
    cardModifier: "measurement-alert-card--cancelled",
    instruction:
      "Не выезжайте. Запись в разделе «Архив».",
  },
  address_requested: {
    title: "Клиент запросил смену адреса",
    badge: "Новый адрес",
    badgeClass: "badge badge-warning",
    cardModifier: "measurement-alert-card--address",
    instruction:
      "Проверьте маршрут. В разделе «Активные» выберите «Принять адрес» или «Отклонить».",
  },
  proposal_declined: {
    title: "Клиент отклонил предложенное время",
    badge: "Перенос отклонён",
    badgeClass: "badge badge-accent",
    cardModifier: "measurement-alert-card--declined",
    instruction:
      "Прежнее время остаётся в силе. Позвоните клиенту перед выездом.",
  },
};

const FALLBACK_COPY: AlertCopy = {
  title: "Требует внимания по замеру",
  badge: "Внимание",
  badgeClass: "badge badge-default",
  cardModifier: "",
  instruction:
    "Проверьте карточку замера. Кнопка «Увидел» только отмечает уведомление и не меняет адрес или статус замера.",
};

function isMeasurementAlert(value: unknown): value is MeasurementAlert {
  if (!value || typeof value !== "object") return false;
  const item = value as Record<string, unknown>;
  return (
    typeof item.id === "number" &&
    typeof item.measurement_id === "number" &&
    typeof item.kind === "string" &&
    typeof item.scheduled_time === "string" &&
    typeof item.created_at === "string"
  );
}

function getAlertCopy(kind: string): AlertCopy {
  return Object.prototype.hasOwnProperty.call(ALERT_COPY, kind)
    ? ALERT_COPY[kind as MeasurementAlertKind]
    : FALLBACK_COPY;
}

function formatBishkekTime(value: string, zone: string): string {
  const timestamp = Date.parse(value);
  if (Number.isNaN(timestamp)) return "—";
  return new Date(timestamp).toLocaleString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
    timeZone: zone || "Asia/Bishkek",
  });
}

type Props = {
  initData: ApiAuth;
  refresh: number;
  zone?: string;
};

export default function MeasurementAlerts({
  initData,
  refresh,
  zone = "Asia/Bishkek",
}: Props) {
  const [alerts, setAlerts] = useState<MeasurementAlert[] | null>(null);
  const [loadError, setLoadError] = useState("");
  const [busyId, setBusyId] = useState<number | null>(null);
  const [actionError, setActionError] = useState<{ id: number; text: string } | null>(null);

  useEffect(() => {
    let ignore = false;
    apiGet<{ items?: unknown[] }>("/api/measurements/alerts", initData)
      .then((data) => {
        if (ignore) return;
        const next = Array.isArray(data?.items)
          ? data.items.filter(isMeasurementAlert)
          : [];
        setAlerts(next);
        setLoadError("");
      })
      .catch(() => {
        if (ignore) return;
        setLoadError(
          "Не удалось загрузить срочные уведомления. Обновите страницу или попробуйте позже."
        );
      });
    return () => {
      ignore = true;
    };
  }, [initData, refresh]);

  async function acknowledge(id: number) {
    if (busyId !== null) return;
    setBusyId(id);
    setActionError(null);
    try {
      await apiPost(`/api/measurements/alerts/${id}/ack`, initData, {});
      setAlerts((prev) => (prev ? prev.filter((item) => item.id !== id) : prev));
    } catch (err) {
      const text =
        err instanceof ApiError && /[а-яё]/i.test(err.detail)
          ? err.detail
          : `Не удалось отметить уведомление №${id}. Повторите попытку.`;
      setActionError({ id, text });
    } finally {
      setBusyId(null);
    }
  }

  const visibleAlerts = alerts ?? [];
  if (!loadError && visibleAlerts.length === 0) {
    return null;
  }

  const hasEscalated = visibleAlerts.some((alert) => Boolean(alert.escalated_at));
  const timeZone = zone || "Asia/Bishkek";

  return (
    <section
      className="measurement-alerts"
      aria-label="Срочные уведомления по замерам"
    >
      {loadError && (
        <p role="alert" className="error-banner">
          {loadError}
        </p>
      )}
      {visibleAlerts.length > 0 && (
        <div
          className={`measurement-alerts-panel${hasEscalated ? " has-escalated" : ""}`}
        >
          <div className="measurement-alerts-header">
            <h3 className="measurement-alerts-title">
              Срочные уведомления · {visibleAlerts.length}
            </h3>
            <p className="measurement-alerts-note">
              Нажмите «Увидел», чтобы закрыть уведомление для всей команды. Адрес и статус замера не меняются.
            </p>
          </div>
          <div className="measurement-alerts-list">
            {visibleAlerts.map((alert) => {
              const copy = getAlertCopy(alert.kind);
              const isEscalated = Boolean(alert.escalated_at);
              const isBusy = busyId === alert.id;
              const cardClasses = [
                "measurement-alert-card",
                copy.cardModifier,
                isEscalated ? "measurement-alert-card--escalated" : "",
              ]
                .filter(Boolean)
                .join(" ");

              return (
                <article
                  key={alert.id}
                  className={cardClasses}
                  aria-busy={isBusy}
                >
                  <div className="measurement-alert-top">
                    <strong className="measurement-alert-heading">
                      {copy.title}
                    </strong>
                    <div className="measurement-alert-badges">
                      <span className={copy.badgeClass}>{copy.badge}</span>
                      {isEscalated && (
                        <span className="badge badge-error">
                          Повторное напоминание
                        </span>
                      )}
                    </div>
                  </div>
                  <div className="measurement-alert-meta">
                    <span>Замер №{alert.measurement_id}</span>
                    <span>
                      Выезд · {formatBishkekTime(alert.scheduled_time, timeZone)}
                    </span>
                    <span>
                      Запрос · {formatBishkekTime(alert.created_at, timeZone)}
                    </span>
                    {alert.escalated_at && (
                      <span>
                        В очереди с {formatBishkekTime(alert.escalated_at, timeZone)}
                      </span>
                    )}
                  </div>
                  <p className="measurement-alert-instruction">
                    {copy.instruction}
                  </p>
                  {actionError?.id === alert.id && (
                    <p role="alert" className="measurement-alert-error">
                      {actionError.text}
                    </p>
                  )}
                  <div className="measurement-alert-actions">
                    <button
                      type="button"
                      className="btn btn-secondary"
                      disabled={busyId !== null}
                      onClick={() => void acknowledge(alert.id)}
                    >
                      {isBusy ? "Сохранение…" : "Увидел"}
                    </button>
                  </div>
                </article>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
}
