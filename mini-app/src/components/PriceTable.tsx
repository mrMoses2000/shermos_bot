import { useMemo, useRef, useState } from "react";
import { ApiError, apiPatch, type ApiAuth } from "../api/client";
import GlassPrices, { isGlassPrice } from "./GlassPrices";

export type Price = {
  id: string;
  name: string;
  category: string;
  amount: number;
  currency: string;
  updated_at?: string;
  metadata?: Record<string, unknown> | string | null;
};

export type Material = {
  id: string;
  kind: "glass" | "frame" | string;
  name: string;
  color?: number[] | null;
  roughness?: number | null;
  price_modifier?: number | null;
  metadata?: Record<string, unknown> | string | null;
};

type SaveStatus = "idle" | "saving" | "saved" | "error";

type Props = {
  initData: ApiAuth;
  materials: Material[];
  prices: Price[];
  onMaterialSaved: (material: Material) => void;
  onPriceSaved: (price: Price) => void;
};

const PARTITION_TYPES = [
  { id: "sliding_2", label: "Раздвижная 2 створки" },
  { id: "sliding_3", label: "Раздвижная 3 створки" },
  { id: "sliding_4", label: "Раздвижная 4 створки" },
  { id: "fixed", label: "Стационарная" },
];

function statusIcon(status: SaveStatus) {
  if (status === "saving") return "…";
  if (status === "saved") return " ✓";
  if (status === "error") return " ✗";
  return "";
}

function toRgba(color?: number[] | null) {
  if (!color || color.length < 3) return "transparent";
  const [r, g, b, a = 1] = color;
  return `rgba(${Math.round(r * 255)}, ${Math.round(g * 255)}, ${Math.round(b * 255)}, ${a})`;
}

function metadataOf(item: { metadata?: Record<string, unknown> | string | null }): Record<string, unknown> {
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

function PriceRow({
  editProps,
  label,
}: {
  editProps?: Parameters<typeof EditableNumber>[0];
  label: string;
}) {
  return (
    <tr>
      <td>{label}</td>
      <td className="mono text-right">
        {editProps ? <EditableNumber {...editProps} /> : <span className="text-muted">—</span>}
      </td>
    </tr>
  );
}

export default function PriceTable({ initData, materials, onMaterialSaved, onPriceSaved, prices }: Props) {
  const [conflict, setConflict] = useState("");
  const [priceStatus, setPriceStatus] = useState<Record<string, SaveStatus>>({});
  const [materialStatus, setMaterialStatus] = useState<Record<string, SaveStatus>>({});
  const inFlightPricesRef = useRef<Set<string>>(new Set());
  const inFlightMaterialsRef = useRef<Set<string>>(new Set());

  const basePrices = useMemo(
    () => prices.filter((p) => {
      const m = metadataOf(p);
      return p.category === "base" && m.partition_type && m.glass_category;
    }),
    [prices],
  );
  const extraRates = prices.filter((p) => p.category === "base" && metadataOf(p).family);
  const addons = prices.filter((p) => p.category === "addon" && !isGlassPrice(p));
  const modifiers = prices.filter((p) => p.category === "modifier" || p.category === "discount");
  const frameMaterials = materials.filter((m) => m.kind === "frame");

  const findBase = (pt: string, gc: string) =>
    basePrices.find((p) => {
      const metadata = metadataOf(p);
      return metadata.partition_type === pt && metadata.glass_category === gc;
    });

  const savePrice = async (price: Price, amount: number): Promise<boolean> => {
    if (inFlightPricesRef.current.has(price.id)) return false;
    inFlightPricesRef.current.add(price.id);
    setPriceStatus((s) => ({ ...s, [price.id]: "saving" }));
    try {
      const saved = await apiPatch<Price>(`/api/pricing/prices/${price.id}`, initData, { amount, expected_version: price.updated_at });
      onPriceSaved(saved);
      setPriceStatus((s) => ({ ...s, [price.id]: "saved" }));
      return true;
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) setConflict(error.detail);
      setPriceStatus((s) => ({ ...s, [price.id]: "error" }));
      return false;
    } finally {
      inFlightPricesRef.current.delete(price.id);
    }
  };

  const saveMaterialMod = async (mat: Material, pm: number): Promise<boolean> => {
    if (inFlightMaterialsRef.current.has(mat.id)) return false;
    inFlightMaterialsRef.current.add(mat.id);
    setMaterialStatus((s) => ({ ...s, [mat.id]: "saving" }));
    try {
      const saved = await apiPatch<Material>(`/api/pricing/materials/${mat.id}`, initData, { price_modifier: pm });
      onMaterialSaved(saved);
      setMaterialStatus((s) => ({ ...s, [mat.id]: "saved" }));
      return true;
    } catch {
      setMaterialStatus((s) => ({ ...s, [mat.id]: "error" }));
      return false;
    } finally {
      inFlightMaterialsRef.current.delete(mat.id);
    }
  };

  const edit = (p: Price, unset = false) => (
    <EditableNumber label={p.name} value={p.amount} suffix="$/м²" unset={unset}
      status={priceStatus[p.id] || "idle"} onSave={(v) => savePrice(p, v)} />
  );

  return (
    <div className="pricing-stack">
      {[...Object.values(priceStatus), ...Object.values(materialStatus)].includes("error") &&
        <div className="error-banner" role="alert">{conflict || "Не удалось сохранить значение. Повторите изменение в строке со знаком ✗."}</div>}

      <GlassPrices prices={prices} edit={(p) => edit(p, Boolean(metadataOf(p).unset))} />

      {/* ===== BASE RATES — one section per partition type ===== */}
      {PARTITION_TYPES.map((pt) => {
        const std = findBase(pt.id, "standard");
        const tex = findBase(pt.id, "textured");
        return (
          <section className="pricing-section" key={pt.id}>
            <h3 className="pricing-section-title">{pt.label}</h3>
            <div className="table-card">
              <table className="data-table price-edit-table">
                <thead>
                  <tr>
                    <th className="table-header">Стекло</th>
                    <th className="table-header text-right">Цена за м²</th>
                  </tr>
                </thead>
                <tbody>
                  <PriceRow
                    label="Прозрачное / серое / бронза"
                    editProps={
                      std
                        ? {
                            label: `${pt.label} — стандартное`,
                            value: std.amount,
                            suffix: "$/м²",
                            status: priceStatus[std.id] || "idle",
                            onSave: (v) => savePrice(std, v),
                          }
                        : undefined
                    }
                  />
                  <PriceRow
                    label="Рифлёное"
                    editProps={
                      tex
                        ? {
                            label: `${pt.label} — рифлёное`,
                            value: tex.amount,
                            suffix: "$/м²",
                            status: priceStatus[tex.id] || "idle",
                            onSave: (v) => savePrice(tex, v),
                          }
                        : undefined
                    }
                  />
                </tbody>
              </table>
            </div>
          </section>
        );
      })}

      {/* ===== RATES OUTSIDE THE PRINTED PRICE LIST ===== */}
      {extraRates.length > 0 && (
        <section className="pricing-section">
          <h3 className="pricing-section-title">Душевые, цельное стекло и распашные двери</h3>
          <p className="pricing-section-hint">
            Пока цены нет, бот говорит, что мастер назовёт её после замера. Впишите ставку с фурнитурой, и бот начнёт считать сам. Для серого, бронзы и рифлёного нужна ещё доплата в разделе «Стекло».
          </p>
          <div className="table-card">
            <table className="data-table price-edit-table">
              <thead>
                <tr>
                  <th className="table-header">Изделие</th>
                  <th className="table-header text-right">Цена за м²</th>
                </tr>
              </thead>
              <tbody>
                {extraRates.map((p) => (
                  <PriceRow key={p.id} label={p.name} editProps={{
                    label: p.name, value: p.amount, suffix: "$/м²", unset: !p.amount,
                    status: priceStatus[p.id] || "idle", onSave: (v) => savePrice(p, v),
                  }} />
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* ===== ADDONS ===== */}
      <section className="pricing-section">
        <h3 className="pricing-section-title">Доп. услуги</h3>
        <div className="table-card">
          <table className="data-table price-edit-table">
            <thead>
              <tr>
                <th className="table-header">Услуга</th>
                <th className="table-header text-right">Цена</th>
              </tr>
            </thead>
            <tbody>
              {addons.map((p) => {
                const meta = metadataOf(p);
                const unit = meta.unit === "piece" ? "$/шт" : meta.unit === "sqm" ? "$/м²" : p.currency;
                return (
                  <PriceRow
                    key={p.id}
                    label={p.name}
                    editProps={{
                      label: p.name,
                      value: p.amount,
                      suffix: unit,
                      status: priceStatus[p.id] || "idle",
                      onSave: (v) => savePrice(p, v),
                    }}
                  />
                );
              })}
            </tbody>
          </table>
        </div>
      </section>

      {/* ===== MODIFIERS ===== */}
      <section className="pricing-section">
        <h3 className="pricing-section-title">Наценки и скидки</h3>
        <div className="table-card">
          <table className="data-table price-edit-table">
            <thead>
              <tr>
                <th className="table-header">Правило</th>
                <th className="table-header text-right">Значение</th>
              </tr>
            </thead>
            <tbody>
              {modifiers.map((p) => (
                <PriceRow
                  key={p.id}
                  label={p.name}
                  editProps={{
                    label: p.name,
                    value: p.amount,
                    suffix: p.currency === "%" ? "%" : p.currency,
                    status: priceStatus[p.id] || "idle",
                    onSave: (v) => savePrice(p, v),
                  }}
                />
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {/* ===== FRAME ===== */}
      <section className="pricing-section">
        <h3 className="pricing-section-title">Профиль (рамка)</h3>
        <p className="pricing-section-hint">Для отмеченных рам действует наценка за цвет из прайса.</p>
        <div className="table-card">
          <table className="data-table price-edit-table">
            <thead>
              <tr>
                <th className="table-header">Цвет</th>
                <th className="table-header text-right">Наценка</th>
              </tr>
            </thead>
            <tbody>
              {frameMaterials.map((mat) => (
                <tr key={mat.id}>
                  <td>
                    <span className="material-name-cell">
                      <span className="material-swatch" style={{ background: toRgba(mat.color) }} />
                      <span>{mat.name}</span>
                    </span>
                  </td>
                  <td className="mono text-right">
                    <label className="form-checkbox">
                      <input type="checkbox" disabled={materialStatus[mat.id] === "saving"}
                        checked={Number(mat.price_modifier) > 1.001} aria-label={"Наценка за " + mat.name}
                        onChange={event => void saveMaterialMod(mat, event.target.checked ? 1.04 : 1)} />
                      {Number(mat.price_modifier) > 1.001 ? "Да" : "Нет"}
                    </label>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
