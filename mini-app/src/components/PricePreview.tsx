import { useEffect, useRef, useState } from "react";
import { apiPost, reason, type ApiAuth } from "../api/client";
import { amount } from "../format";
import { GROUPS, typesOf } from "./PartitionTypes";
import { metadataOf, type Group, type Kinds, type Material, type PartitionType, type Price } from "./PriceCell";
import { Section } from "./PriceRows";
import { isMatting, isPattern } from "./PriceTable";
import { formsFor } from "./TypeForm";

type Sum = {
  /** The type that counts for these sizes, and all its prices in words. */
  product: string;
  ladder?: string;
  lines: { name: string; amount: number }[];
  total_price: number | null;
  total_kgs?: number | null;
  reason: string | null;
};

const WIDTHS = ["width_a", "width_b", "width_c"];
const TWO_WALLS = ["Ширина спереди, м", "Ширина сбоку, м"];
/** Walls that have to be measured, in the order of WIDTHS. Other forms have one. */
const WALLS: Record<string, string[]> = {
  corner: TWO_WALLS, corner_entry: TWO_WALLS, pentagon: TWO_WALLS,
  niche: ["Ширина спереди, м", "Ширина слева, м", "Ширина справа, м"],
};

/** Usual sizes to begin with: the first wall, the others, the height. */
const SIZES: Record<Group, [string, string, string]> = {
  framed: ["3", "1", "2.7"], glass: ["3", "1", "2.7"], shower: ["1.2", "1", "2"], bath: ["1.5", "0.7", "1.5"],
};

/** The owner checks how the prices above add up. It is the calculation of the bot, not a copy of it. */
export default function PricePreview({ initData, kinds, materials, prices, types, rate }: {
  initData: ApiAuth;
  kinds: Kinds;
  materials: Material[];
  prices: Price[];
  types: PartitionType[];
  /** Saved a moment ago on this page: the sum in KGS depends on it. */
  rate?: number | null;
}) {
  const [productId, setProductId] = useState("");
  const [formId, setFormId] = useState("");
  const [sum, setSum] = useState<Sum | null>(null);
  const [issue, setIssue] = useState("");
  const [busy, setBusy] = useState(false);
  const asked = useRef(0);

  /** Another choice or another price: the old sum is not true any more, also the one that is still on its way. */
  const forget = () => {
    asked.current += 1;
    setSum(null);
    setIssue("");
  };
  useEffect(forget, [prices, types, materials, rate]);

  const active = prices.filter((p) => p.is_active !== false);
  const groups = (Object.keys(GROUPS) as Group[]).map((group) => ({
    group, products: typesOf(types, group, kinds[group]).filter((type) => type.is_active && type.look.opening !== "other"),
  }));
  const products = groups.flatMap((one) => one.products);
  const product = products.find((p) => p.id === productId) ?? products[0];
  if (!product) return null;
  const { group, opening, form: ownForm } = product.look;
  const forms = formsFor(kinds[group], opening);
  const form = ownForm || (forms.find((one) => one.id === formId) ?? forms[0])?.id;
  const walls = WALLS[form ?? ""] ?? ["Ширина, м"];
  const [first, others, height] = SIZES[group];

  const options = (kind: Material["kind"]) => materials.filter((m) => m.kind === kind && m.is_active !== false)
    .map((m) => <option key={m.id} value={m.id.slice(kind.length + 1)}>{m.name}</option>);
  const asks = active.filter((p) => p.category === "service" && metadataOf(p).mode !== "always");
  // Bars need a metal profile, and only sliding partitions in a profile pay for the handle apart.
  const pattern = group === "framed" && active.find(isPattern);
  const handle = group === "framed" && opening.startsWith("sliding") && active.find((p) => p.id === "addon_handle");

  return (
    <Section title="Проверить расчёт" hint="Та же сумма, что получит клиент. Заказ не создаётся.">
      <form className="table-card pricing-add-card form-grid" onChange={forget} onSubmit={async (e) => {
        e.preventDefault();
        const fields = new FormData(e.currentTarget);
        forget();
        const mine = asked.current;
        setBusy(true);
        try {
          const answer = await apiPost<Sum>("/api/pricing/preview", initData, {
            kind: product.id, form: form ?? null, height: Number(fields.get("height")),
            ...Object.fromEntries(walls.map((_, i) => [WIDTHS[i], Number(fields.get(WIDTHS[i]))])),
            glass_type: fields.get("glass"), frame_color: fields.get("frame"), matting: fields.get("matting"),
            add_handle: fields.has("handle"), complex_pattern: fields.has("pattern"),
            services: Object.fromEntries(fields.getAll("service").map((id) => [id, 1])),
          });
          if (mine === asked.current) setSum(answer);
        } catch (error) {
          if (mine === asked.current) setIssue(reason(error, "Не удалось посчитать. Проверьте размеры и интернет."));
        } finally { setBusy(false); }
      }}>
        <label className="form-group"><span className="form-label">Изделие</span>
          <select className="form-select" name="product" value={product.id} onChange={(e) => setProductId(e.target.value)}>
            {groups.map((one) => one.products.length > 0 && (
              <optgroup key={one.group} label={GROUPS[one.group].title}>
                {one.products.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              </optgroup>
            ))}
          </select></label>
        {!ownForm && (
          <label className="form-group"><span className="form-label">Форма</span>
            <select className="form-select" name="form" value={form} onChange={(e) => setFormId(e.target.value)}>
              {forms.map((one) => <option key={one.id} value={one.id}>{one.name}</option>)}
            </select></label>
        )}
        {walls.map((label, i) => (
          <label className="form-group" key={group + i}><span className="form-label">{label}</span>
            <input className="form-input" type="number" name={WIDTHS[i]} min="0.3" max="10" step="0.01"
              defaultValue={i ? others : first} required /></label>
        ))}
        <label className="form-group" key={group}><span className="form-label">Высота, м</span>
          <input className="form-input" type="number" name="height" min="0.5" max="5" step="0.01" defaultValue={height} required /></label>
        <label className="form-group"><span className="form-label">Стекло</span>
          <select className="form-select" name="glass">{options("glass")}</select></label>
        <label className="form-group"><span className="form-label">Матировка</span>
          <select className="form-select" name="matting">
            <option value="none">Без матировки</option>
            {active.filter(isMatting).map((p) => <option key={p.id} value={p.id.slice("addon_".length)}>{p.name}</option>)}
          </select></label>
        <label className="form-group"><span className="form-label">Профиль</span>
          <select className="form-select" name="frame">{options("frame")}</select></label>
        <div className="form-group">
          {handle && <label className="form-checkbox"><input type="checkbox" name="handle" /> {handle.name}</label>}
          {pattern && <label className="form-checkbox"><input type="checkbox" name="pattern" /> {pattern.name}</label>}
          {asks.map((p) => (
            <label className="form-checkbox" key={p.id}><input type="checkbox" name="service" value={p.id} /> {p.name}</label>
          ))}
        </div>
        <button className="btn btn-primary" disabled={busy}>{busy ? "Считаю…" : "Посчитать"}</button>
        {issue && <p role="alert" className="error-banner">{issue}</p>}
        {sum && (
          <div className="preview-sum" role="status">
            <p>{sum.product}{sum.ladder && `. Цены: ${sum.ladder}`}</p>
            <strong>{sum.total_price == null ? "Цену назовёт мастер после замера"
              : `Итого ${amount(sum.total_price, "$")}${sum.total_kgs == null ? "" : ` · ${amount(sum.total_kgs, "сом")}`}`}</strong>
            {sum.reason && <p>{sum.reason}</p>}
            {sum.lines.length > 0 && (
              <ul>{sum.lines.map((line, i) => <li key={i}>{line.name}: {amount(line.amount, "$").replace("-", "−")}</li>)}</ul>
            )}
          </div>
        )}
      </form>
    </Section>
  );
}
