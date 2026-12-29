import { useRef, useState } from "react";
import { ApiError, apiPatch, reason, type ApiAuth } from "../api/client";

export type Group = "framed" | "glass" | "shower" | "bath";
/** The size that chooses the step of a price. "side" is the longer side of a corner. */
export type Measure = "none" | "width" | "side" | "area";
type Named = { id: string; name: string };

/** What the owner chooses from when he describes a type. Only these can be drawn, so the list comes from the server. */
export type Kinds = Record<Group, { name: string; openings: Named[]; forms: (Named & { openings: string[]; measures: Measure[] })[] }>;

/** A price up to a size. Without a limit it is for everything larger, without sums the master names it. */
export type Step = { up_to: number | null; per_item: number | null; per_sqm: number | null; sqm_included: number };

export type PartitionType = {
  id: string;
  name: string;
  look: { group: Group; opening: string; form?: string | null };
  measure: Measure;
  note: string;
  is_active: boolean;
  updated_at: string;
  steps: Step[];
  /** Surcharges for this type alone, by the id of the general one. */
  own: Record<string, number>;
};

export type Price = {
  id: string;
  name: string;
  category: string;
  amount: number | string;
  currency: string;
  is_active?: boolean;
  updated_at?: string;
  metadata?: Record<string, unknown> | string | null;
  /** Glass or a colour of the profile that the surcharge is for. */
  material_id?: string | null;
};

export type Material = {
  id: string;
  kind: "glass" | "frame";
  name: string;
  look: string;
  color?: number[] | null;
  is_active?: boolean;
};

/** What every block of the page needs to show and change prices. */
export type PriceList = {
  initData: ApiAuth;
  prices: Price[];
  onPriceSaved: (price: Price) => void;
  /** Reads the lists again: somebody else could have changed them, or an answer was lost on the way. */
  reload: () => Promise<void>;
};

export const NOT_SAVED = "Не удалось сохранить. Проверьте интернет и повторите.";

export function metadataOf(item: Pick<Price, "metadata">): Record<string, unknown> {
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
  return Boolean(metadataOf(price).unset);
}

export function unitOf(price: Price): string {
  if (price.currency === "%") return "%";
  const unit = metadataOf(price).unit;
  if (unit === "piece") return "$/шт";
  return unit === "order" ? "$ за заказ" : "$/м²";
}

/** One way to show and save any number of the price list: a price, a percent or the area of the discount. */
export default function PriceCell({ initData, price, onPriceSaved, reload, field = "amount" }: Omit<PriceList, "prices"> & {
  price: Price;
  field?: "amount" | "threshold_sqm";
}) {
  const isArea = field === "threshold_sqm";
  const unset = !isArea && isUnset(price);
  const value = Number(isArea ? metadataOf(price).threshold_sqm : price.amount);
  const suffix = isArea ? "м²" : unitOf(price);
  const shown = unset ? "цену называет мастер" : `${value} ${suffix}`;
  const label = isArea ? `${price.name}, площадь` : price.name;
  const maxVal = suffix === "%" ? 100 : 99999999;

  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  /** What stood here when the field was opened. Another value now means that somebody has changed it. */
  const [opened, setOpened] = useState("");
  const [status, setStatus] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const [issue, setIssue] = useState("");
  const savingRef = useRef(false);

  const parsed = Number(draft.trim().replace(",", "."));
  const isDirty = draft.trim() === "" || parsed !== value || unset;
  const busy = status === "saving";

  async function save(change: Record<string, unknown>) {
    if (savingRef.current) return;
    savingRef.current = true;
    setStatus("saving");
    setIssue("");
    try {
      onPriceSaved(await apiPatch<Price>(`/api/pricing/prices/${price.id}`, initData, { ...change, expected_version: price.updated_at }));
      setStatus("saved");
      setEditing(false);
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) await reload().catch(() => undefined);
      setStatus("error");
      setIssue(reason(error, NOT_SAVED));
    } finally {
      savingRef.current = false;
    }
  }

  const commit = () => {
    if (!draft.trim() || !Number.isFinite(parsed) || parsed < 0 || parsed > maxVal || (isArea && parsed === 0)) {
      setIssue(isArea ? "Введите площадь больше 0." : suffix === "%" ? "Введите число от 0 до 100." : "Введите число от 0 до 99 999 999.");
    } else if (isDirty) void save({ [field]: parsed });
    else setEditing(false);
  };

  if (editing) {
    return (
      <form
        className={`inline-price${isDirty ? " inline-price-dirty" : ""}`}
        onSubmit={(event) => {
          event.preventDefault();
          commit();
        }}
      >
        <input
          autoFocus
          required
          min="0"
          max={maxVal}
          aria-label={label}
          aria-invalid={issue ? true : undefined}
          className="inline-number-input"
          disabled={busy}
          inputMode="decimal"
          onChange={(e) => {
            setDraft(e.target.value);
            setIssue("");
          }}
          onKeyDown={(e) => {
            if (e.key === "Escape" && !busy) setEditing(false);
          }}
          step="0.01"
          type="number"
          value={draft}
        />
        <button className="btn btn-primary btn-sm" disabled={busy}>{busy ? "Сохранение…" : "Сохранить"}</button>
        <button className="btn btn-secondary btn-sm" type="button" disabled={busy} onClick={() => setEditing(false)}>Отмена</button>
        {!isArea && !unset && price.category === "glass" && (
          <button className="btn btn-secondary btn-sm" type="button" disabled={busy} onClick={() => void save({ unset: true })}>
            Цену назовёт мастер
          </button>
        )}
        {price.category === "glass" && <span className="inline-price-hint">0 означает «без доплаты».</span>}
        {shown !== opened && <span className="inline-draft-hint">Сейчас в прайсе: {shown}</span>}
        {issue ? <span className="inline-price-error" role="alert">{issue}</span>
          : isDirty && <span className="inline-draft-hint">Не сохранено</span>}
      </form>
    );
  }

  return (
    <button
      className="inline-edit-button mono"
      aria-label={unset ? `${label}: указать цену` : `${label} ${shown}`}
      onClick={() => {
        setDraft(unset ? "" : String(value));
        setOpened(shown);
        setIssue("");
        setStatus("idle");
        setEditing(true);
      }}
      type="button"
    >
      <span>{unset ? "Указать цену" : <>{value} <span className="text-muted">{suffix}</span></>}</span>
      <span className="edit-pencil" aria-hidden="true"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M4 20h4L19 9l-4-4L4 16zM13 7l4 4" /></svg></span>
      {status === "saved" && <span className="save-status">✓</span>}
    </button>
  );
}
