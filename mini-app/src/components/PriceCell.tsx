import { useRef, useState, type ReactNode } from "react";
import { ApiError, apiPatch, type ApiAuth } from "../api/client";

export type Price = {
  id: string;
  name: string;
  category: string;
  amount: number;
  currency: string;
  is_active?: boolean;
  updated_at?: string;
  metadata?: Record<string, unknown> | string | null;
};

export type Material = {
  id: string;
  kind: "glass" | "frame" | string;
  name: string;
  color?: number[] | null;
  roughness?: number | null;
  is_active?: boolean;
  metadata?: Record<string, unknown> | string | null;
};

type SaveStatus = "idle" | "saving" | "saved" | "error";

function statusIcon(status: SaveStatus) {
  if (status === "saving") return "…";
  if (status === "saved") return " ✓";
  if (status === "error") return " ✗";
  return "";
}

export function metadataOf(item: { metadata?: Record<string, unknown> | string | null }): Record<string, unknown> {
  if (!item.metadata) return {};
  if (typeof item.metadata === "string") {
    try {
      const parsed = JSON.parse(item.metadata);
      return parsed && typeof parsed === "object" ? (parsed as Record<string, unknown>) : {};
    } catch {
      return {};
    }
  }
  return item.metadata;
}

/** "Not named by the owner yet" differs from zero: the client hears such a price after the visit. */
export function isUnset(price: Price): boolean {
  const meta = metadataOf(price);
  return Boolean(meta.unset) || Boolean(meta.family && !price.amount);
}

export function unitOf(price: Price): string {
  if (price.currency === "%") return "%";
  const unit = metadataOf(price).unit;
  return unit === "piece" ? "$/шт" : unit === "order" ? "$ за заказ" : "$/м²";
}

function EditableNumber({
  label,
  onSave,
  status,
  suffix,
  unset = false,
  value,
}: {
  label: string;
  onSave: (value: number) => Promise<boolean>;
  status: SaveStatus;
  suffix?: string;
  /** The owner has not named this price yet. */
  unset?: boolean;
  value: number;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(unset ? "" : String(value));
  const [localError, setLocalError] = useState("");
  const committingRef = useRef(false);

  const maxVal = suffix === "%" ? 100 : 99999999;
  const trimmed = draft.trim().replace(",", ".");
  const parsed = Number(trimmed);
  const isDirty = trimmed === "" || !Number.isFinite(parsed) || parsed !== value || unset;

  const cancel = () => {
    if (committingRef.current || status === "saving") return;
    setDraft(unset ? "" : String(value));
    setLocalError("");
    setEditing(false);
  };

  const commit = async () => {
    if (committingRef.current || status === "saving") return;
    if (!trimmed || !Number.isFinite(parsed) || parsed < 0 || parsed > maxVal) {
      setLocalError(
        suffix === "%"
          ? "Введите число от 0 до 100."
          : "Введите число от 0 до 99 999 999.",
      );
      return;
    }
    if (parsed === value && !unset) {
      setLocalError("");
      setEditing(false);
      return;
    }
    committingRef.current = true;
    setLocalError("");
    try {
      const ok = await onSave(parsed);
      if (ok) {
        setEditing(false);
      } else {
        setLocalError("Не удалось сохранить.");
      }
    } finally {
      committingRef.current = false;
    }
  };

  if (editing) {
    const busy = status === "saving" || committingRef.current;
    return (
      <form
        className={`inline-price${isDirty ? " inline-price-dirty" : ""}`}
        onSubmit={(event) => {
          event.preventDefault();
          void commit();
        }}
      >
        <input
          autoFocus
          required
          min="0"
          max={maxVal}
          aria-label={label}
          aria-invalid={localError ? true : undefined}
          className="inline-number-input"
          disabled={busy}
          inputMode="decimal"
          onChange={(e) => {
            setDraft(e.target.value);
            if (localError) setLocalError("");
          }}
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              e.preventDefault();
              cancel();
            }
          }}
          step="0.01"
          type="number"
          value={draft}
        />
        <button className="btn btn-primary btn-sm" aria-label="Сохранить" disabled={busy}>
          {busy ? "Сохранение…" : "Сохранить"}
        </button>
        <button className="btn btn-secondary btn-sm" type="button" disabled={busy} onClick={cancel}>
          Отмена
        </button>
        {localError ? (
          <span className="inline-price-error" role="alert">{localError}</span>
        ) : isDirty ? (
          <span className="inline-draft-hint">Не сохранено</span>
        ) : null}
      </form>
    );
  }

  const ariaLabel = unset ? `${label}: указать цену` : suffix ? `${label} ${value} ${suffix}` : `${label} ${value}`;
  return (
    <button
      className="inline-edit-button mono"
      aria-label={ariaLabel}
      disabled={status === "saving"}
      onClick={() => {
        setDraft(unset ? "" : String(value));
        setLocalError("");
        setEditing(true);
      }}
      type="button"
    >
      <span>{unset ? "Указать цену" : value}{suffix && !unset ? <span className="text-muted"> {suffix}</span> : null}</span>
      <span className="edit-pencil" aria-hidden="true"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M4 20h4L19 9l-4-4L4 16zM13 7l4 4" /></svg></span>
      <span className={`save-status save-status-${status}`}>{statusIcon(status)}</span>
    </button>
  );
}

/** One way to show and save any price on the page. */
export function usePriceCells(initData: ApiAuth, onSaved: (price: Price) => void) {
  const [conflict, setConflict] = useState("");
  const [status, setStatus] = useState<Record<string, SaveStatus>>({});
  const inFlight = useRef<Set<string>>(new Set());

  const save = async (price: Price, amount: number): Promise<boolean> => {
    if (inFlight.current.has(price.id)) return false;
    inFlight.current.add(price.id);
    setStatus((all) => ({ ...all, [price.id]: "saving" }));
    try {
      onSaved(await apiPatch<Price>(`/api/pricing/prices/${price.id}`, initData, { amount, expected_version: price.updated_at }));
      setStatus((all) => ({ ...all, [price.id]: "saved" }));
      return true;
    } catch (error) {
      setConflict(error instanceof ApiError && error.status === 409 ? error.detail : "");
      setStatus((all) => ({ ...all, [price.id]: "error" }));
      return false;
    } finally {
      inFlight.current.delete(price.id);
    }
  };

  const cell = (price: Price): ReactNode => (
    <EditableNumber
      label={price.name}
      value={Number(price.amount)}
      suffix={unitOf(price)}
      unset={isUnset(price)}
      status={status[price.id] || "idle"}
      onSave={(amount) => save(price, amount)}
    />
  );
  const problem = Object.values(status).includes("error")
    ? conflict || "Не удалось сохранить значение. Повторите изменение в строке со знаком ✗."
    : "";
  return { cell, problem };
}
