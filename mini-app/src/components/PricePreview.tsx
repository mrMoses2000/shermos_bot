import { useState } from "react";
import { ApiError, apiPost, type ApiAuth } from "../api/client";
import { metadataOf, type Material, type Price } from "./PriceCell";
import { Section } from "./PriceTable";

type Sum = {
  total_price: number | null;
  on_request?: boolean;
  details: Record<string, unknown> & { services?: { name: string; amount: number }[] };
};

const PRODUCTS: Record<string, { label: string; fields: Record<string, unknown> }> = {
  sliding_2: { label: "Раздвижная, 2 створки", fields: { cols: 2 } },
  sliding_3: { label: "Раздвижная, 3 створки", fields: { cols: 3 } },
  sliding_4: { label: "Раздвижная, 4 створки", fields: { cols: 4 } },
  fixed: { label: "Без двери", fields: { cols: 2 } },
  shower: { label: "Душевая раздвижная", fields: { place: "bathroom", partition_type: "sliding_2" } },
  shower_swing: { label: "Душевая с распашной дверью", fields: { place: "bathroom", partition_type: "swing" } },
  glass: { label: "Цельное стекло без двери", fields: { place: "office", system: "frameless", partition_type: "fixed" } },
  glass_swing: { label: "Цельное стекло с дверью", fields: { place: "office", system: "frameless", partition_type: "swing" } },
};

const LINES: [string, string][] = [
  ["base_price", "Изделие"], ["glass_price", "Стекло"], ["frame_surcharge", "Цвет профиля"],
  ["handle_price", "Ручка"], ["volume_discount", "Скидка за объём"],
];

/** The owner checks how the prices above add up. It is the calculation of the bot, not a copy of it. */
export default function PricePreview({ initData, materials, prices }: { initData: ApiAuth; materials: Material[]; prices: Price[] }) {
  const [sum, setSum] = useState<Sum | null>(null);
  const [issue, setIssue] = useState("");
  const [busy, setBusy] = useState(false);
  const active = materials.filter((m) => m.is_active !== false);
  const asked = prices.filter((p) => p.category === "service" && p.is_active !== false && metadataOf(p).mode !== "always");
  const options = (kind: string) => active.filter((m) => m.kind === kind)
    .map((m) => <option key={m.id} value={m.id.slice(kind.length + 1)}>{m.name}</option>);

  return (
    <Section title="Проверить расчёт" hint="Та же сумма, что получит клиент. Заказ не создаётся.">
      <form className="table-card pricing-add-card form-grid" onSubmit={async (e) => {
        e.preventDefault();
        const fields = new FormData(e.currentTarget);
        const product = String(fields.get("product"));
        setBusy(true);
        setIssue("");
        try {
          setSum(await apiPost<Sum>("/api/pricing/preview", initData, {
            place: "room", shape: "Прямая", partition_type: product, rows: 1, matting: "none",
            width_a: Number(fields.get("width")), height: Number(fields.get("height")),
            glass_type: fields.get("glass"), frame_color: fields.get("frame"), add_handle: fields.get("handle") === "on",
            services: Object.fromEntries(fields.getAll("service").map((id) => [id, 1])),
            ...PRODUCTS[product].fields,
          }));
        } catch (error) {
          setSum(null);
          setIssue(error instanceof ApiError && /[а-яё]/i.test(error.detail) ? error.detail : "Не удалось посчитать. Проверьте размеры.");
        } finally { setBusy(false); }
      }}>
        <label className="form-group"><span className="form-label">Изделие</span>
          <select className="form-select" name="product">
            {Object.entries(PRODUCTS).map(([id, item]) => <option key={id} value={id}>{item.label}</option>)}
          </select></label>
        <label className="form-group"><span className="form-label">Ширина, м</span>
          <input className="form-input" type="number" name="width" min="0.3" max="10" step="0.01" defaultValue="3" required /></label>
        <label className="form-group"><span className="form-label">Высота, м</span>
          <input className="form-input" type="number" name="height" min="0.5" max="5" step="0.01" defaultValue="2.7" required /></label>
        <label className="form-group"><span className="form-label">Стекло</span>
          <select className="form-select" name="glass">{options("glass")}</select></label>
        <label className="form-group"><span className="form-label">Профиль</span>
          <select className="form-select" name="frame">{options("frame")}</select></label>
        <div className="form-group">
          <label className="form-checkbox"><input type="checkbox" name="handle" /> Дверная ручка</label>
          {asked.map((p) => (
            <label className="form-checkbox" key={p.id}><input type="checkbox" name="service" value={p.id} /> {p.name}</label>
          ))}
        </div>
        <button className="btn btn-primary" disabled={busy}>{busy ? "Считаю…" : "Посчитать"}</button>
        {issue && <p role="alert" className="error-banner">{issue}</p>}
        {sum && (
          <div className="preview-sum" role="status">
            {sum.total_price === null
              ? <strong>Цену мастер назовёт после замера: ставка изделия или стекла не указана.</strong>
              : <>
                  <strong>Итого {sum.total_price} $</strong>
                  <ul>
                    {LINES.filter(([key]) => Number(sum.details[key])).map(([key, label]) => (
                      <li key={key}>{label}: {key === "volume_discount" ? "−" : ""}{String(sum.details[key])} $</li>
                    ))}
                    {(sum.details.services ?? []).map((line) => <li key={line.name}>{line.name}: {line.amount} $</li>)}
                  </ul>
                </>}
          </div>
        )}
      </form>
    </Section>
  );
}
