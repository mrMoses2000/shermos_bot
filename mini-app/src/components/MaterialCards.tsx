import { useState, type FormEvent, type ReactNode } from "react";
import { ApiError, apiPatch, apiPost, type ApiAuth } from "../api/client";
import { metadataOf, usePriceCells, type Material, type Price } from "./PriceCell";
import { Section } from "./PriceTable";

export function hexToRgbFloats(hex: string): [number, number, number] {
  const n = parseInt(/^#?([0-9a-f]{6})$/i.exec(hex.trim())?.[1] ?? "cccccc", 16);
  return [(n >> 16) & 0xff, (n >> 8) & 0xff, n & 0xff].map((v) => v / 255) as [number, number, number];
}

export function colorToHex(color?: number[] | null): string {
  return "#" + (color && color.length >= 3 ? color : [0.8, 0.8, 0.8]).slice(0, 3)
    .map((v) => Math.round(Math.max(0, Math.min(1, v)) * 255).toString(16).padStart(2, "0")).join("");
}

const TEXT = {
  glass: {
    title: "Стекло",
    hint: "Доплата прибавляется к цене изделия за каждый м². Цвет виден на картинке, которую получает клиент.",
    add: "Добавить стекло",
    example: "Например, синее",
  },
  frame: {
    title: "Цвет профиля",
    hint: "Наценка в процентах к цене изделия. Цвет виден на картинке, которую получает клиент.",
    add: "Добавить цвет профиля",
    example: "Например, графит",
  },
};

const SCOPES: Record<string, string> = { framed: "В перегородках с профилем", frameless: "В душевых и цельном стекле" };

export default function MaterialCards({ initData, kind, materials, prices, onChanged, onPriceSaved }: {
  initData: ApiAuth;
  kind: "glass" | "frame";
  materials: Material[];
  prices: Price[];
  /** A material changed: load the list and its price rows again. */
  onChanged: () => Promise<void>;
  onPriceSaved: (price: Price) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState("");
  const [done, setDone] = useState("");
  const { cell, problem } = usePriceCells(initData, onPriceSaved);
  const text = TEXT[kind];

  async function run(work: () => Promise<string>) {
    if (busy) return;
    setBusy(true);
    setIssue("");
    setDone("");
    try {
      const message = await work();
      await onChanged();
      setDone(message);
    } catch (error) {
      setIssue(error instanceof ApiError && /[а-яё]/i.test(error.detail) ? error.detail : "Не удалось сохранить. Повторите попытку.");
    } finally {
      setBusy(false);
    }
  }

  const change = (event: FormEvent<HTMLFormElement>, m: Material) => {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const name = String(fields.get("name")).trim();
    void run(async () => {
      await apiPatch(`/api/pricing/materials/${m.id}`, initData, {
        ...(name && name !== m.name ? { name } : {}),
        color: [...hexToRgbFloats(String(fields.get("color"))), m.color?.[3] ?? (kind === "glass" ? 0.3 : 1)],
      });
      return `«${name || m.name}» сохранено. Новые картинки будут уже с этим цветом.`;
    });
  };

  const add = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const fields = new FormData(form);
    const amount = (key: string) => {
      const value = String(fields.get(key) ?? "").trim().replace(",", ".");
      return value === "" ? null : Number(value);
    };
    void run(async () => {
      const created = await apiPost<Material & { _restored?: boolean }>("/api/pricing/materials", initData, {
        kind,
        name: String(fields.get("name")).trim(),
        color: [...hexToRgbFloats(String(fields.get("color"))), kind === "glass" ? 0.3 : 1],
        ...(kind === "glass"
          ? { roughness: 0.05, framed: amount("framed"), frameless: amount("frameless") }
          : { percent: amount("percent") ?? 0 }),
      });
      form.reset();
      return created._restored
        ? `«${created.name}» уже было в списке. Вернул в продажу с прежними ценами.`
        : `«${created.name}» добавлено. Бот уже предлагает его клиентам и считает с этой ценой.`;
    });
  };

  const pricesOf = (m: Material): ReactNode => {
    const own = prices.filter((p) => metadataOf(p).material === m.id)
      .sort((a, b) => String(metadataOf(a).scope).localeCompare(String(metadataOf(b).scope)));
    if (!own.length) return <p className="material-price"><span>Входит в цену изделия</span></p>;
    return own.map((p) => (
      <p className="material-price" key={p.id}>
        <span>{SCOPES[String(metadataOf(p).scope)] ?? "Наценка"}</span>
        <span className="mono">{cell(p)}</span>
      </p>
    ));
  };

  return (
    <Section title={text.title} hint={text.hint}>
      {(issue || problem) && <div className="error-banner" role="alert">{issue || problem}</div>}
      {done && <p className="info-banner" role="status">{done}</p>}
      <div className="material-list">
        {materials.filter((m) => m.kind === kind).map((m) => {
          const off = m.is_active === false;
          return (
            <article className={off ? "material-tile is-off" : "material-tile"} key={m.id}>
              <div className="material-look" style={{ backgroundColor: colorToHex(m.color) }} />
              <div className="material-info">
                <h4>{m.name}</h4>
                <span className={off ? "badge badge-default" : "badge badge-success"}>{off ? "Нет в продаже" : "В наличии"}</span>
              </div>
              <div className="material-prices">{pricesOf(m)}</div>
              <details>
                <summary>Изменить</summary>
                <form className="material-form" onSubmit={(event) => change(event, m)}>
                  <input className="form-input" name="name" defaultValue={m.name} maxLength={100} required aria-label={`Название · ${m.name}`} />
                  <input type="color" name="color" defaultValue={colorToHex(m.color)} aria-label={`Цвет · ${m.name}`} />
                  <button className="btn btn-primary btn-sm" disabled={busy}>Сохранить</button>
                  <button className="btn btn-secondary btn-sm" type="button" disabled={busy} onClick={() => void run(async () => {
                    await apiPost(`/api/pricing/materials/${m.id}/active`, initData, { is_active: off });
                    return off ? `«${m.name}» снова в продаже.` : `«${m.name}» снято с продажи. Бот его больше не предлагает.`;
                  })}>
                    {off ? "Вернуть в продажу" : "Снять с продажи"}
                  </button>
                </form>
              </details>
            </article>
          );
        })}
      </div>
      <details className="table-card pricing-add-card">
        <summary>{text.add}</summary>
        <form className="form-grid" onSubmit={add}>
          <label className="form-group">
            <span className="form-label">Название</span>
            <input className="form-input" name="name" maxLength={100} placeholder={text.example} required />
          </label>
          <label className="form-group">
            <span className="form-label">Цвет</span>
            <input className="form-input" type="color" name="color" defaultValue="#8a949b" />
          </label>
          {(kind === "glass" ? Object.keys(SCOPES) : ["percent"]).map((key) => (
            <label className="form-group" key={key}>
              <span className="form-label">{SCOPES[key] ? `${SCOPES[key]}, $/м²` : "Наценка, %"}</span>
              <input className="form-input" type="number" name={key} min="0" max={key === "percent" ? 100 : undefined} step="0.01"
                placeholder={key === "percent" ? "0" : "Пусто, если цену называет мастер"} />
            </label>
          ))}
          <button className="btn btn-primary" disabled={busy}>{busy ? "Сохранение…" : "Добавить"}</button>
        </form>
      </details>
    </Section>
  );
}
