import type { ReactNode } from "react";
import type { ApiAuth } from "../api/client";
import { metadataOf, usePriceCells, type Price } from "./PriceCell";

const PRODUCTS: Record<string, string> = {
  sliding_2: "Раздвижная, 2 створки",
  sliding_3: "Раздвижная, 3 створки",
  sliding_4: "Раздвижная, 4 створки",
  fixed: "Без двери",
};

const MATTING_LOOKS: Record<string, string> = {
  addon_matting_solid: "solid",
  addon_matting_band: "band",
  addon_matting_stripes: "fade",
  addon_matting_lines: "lines",
  addon_matting_logo: "pattern",
};

export const isMatting = (price: Price) => price.id in MATTING_LOOKS;

export function Section({ title, hint, children }: { title: string; hint?: string; children: ReactNode }) {
  return (
    <section className="pricing-section">
      <h3 className="pricing-section-title">{title}</h3>
      {hint && <p className="pricing-section-hint">{hint}</p>}
      {children}
    </section>
  );
}

export function PriceRows({ head, rows }: { head: [string, string]; rows: { key: string; label: ReactNode; cell: ReactNode }[] }) {
  return (
    <div className="table-card">
      <table className="data-table price-edit-table">
        <thead>
          <tr>
            <th className="table-header">{head[0]}</th>
            <th className="table-header text-right">{head[1]}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key}>
              <td>{row.label}</td>
              <td className="mono text-right">{row.cell}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Rates of the products, matting and the discount. Glass, profile and services have their own blocks. */
export default function PriceTable({ initData, onPriceSaved, prices, showers }: {
  initData: ApiAuth;
  onPriceSaved: (price: Price) => void;
  prices: Price[];
  /** The owner's own kinds of showers. They stand below the rates that the bot counts with. */
  showers?: ReactNode;
}) {
  const { cell, problem } = usePriceCells(initData, onPriceSaved);
  const order = Object.keys(PRODUCTS);
  const framed = prices
    .filter((p) => p.category === "base" && metadataOf(p).partition_type)
    .sort((a, b) => order.indexOf(String(metadataOf(a).partition_type)) - order.indexOf(String(metadataOf(b).partition_type)));
  const others = prices.filter((p) => p.category === "base" && metadataOf(p).family);
  const isShower = (p: Price) => String(metadataOf(p).family).startsWith("shower_");
  const later = "Цена за м² вместе с фурнитурой. Пока её нет, бот говорит, что цену назовёт мастер после замера.";
  const matting = prices.filter(isMatting);
  const projects = prices.filter((p) => p.category === "project");
  const rules = prices.filter((p) => p.category === "modifier" || p.category === "discount");

  return (
    <div className="pricing-stack">
      {problem && <div className="error-banner" role="alert">{problem}</div>}
      {framed.length > 0 && (
        <Section title="Перегородки в профиле" hint="Цена за м² с прозрачным стеклом и чёрным профилем. Доплаты за другое стекло и цвет прибавятся сами.">
          <PriceRows head={["Изделие", "Цена за м²"]} rows={framed.map((p) => ({
            key: p.id, label: PRODUCTS[String(metadataOf(p).partition_type)] ?? p.name, cell: cell(p),
          }))} />
        </Section>
      )}
      {(["Душевые", "Цельное стекло и распашные двери"] as const).map((title) => {
        const rows = others.filter((p) => isShower(p) === (title === "Душевые"));
        const list = title === "Душевые" ? showers : null;
        return (rows.length > 0 || list) && (
          <Section key={title} title={title} hint={later}>
            {rows.length > 0 && (
              <PriceRows head={["Изделие", "Цена за м²"]} rows={rows.map((p) => ({ key: p.id, label: p.name, cell: cell(p) }))} />
            )}
            {list}
          </Section>
        );
      })}
      {projects.length > 0 && (
        <Section title="Проекты дизайнеров" hint="Цена за м² в сметах по чертежам. Остальные изделия там считаются по таблице выше. Клиентам в чате эти ставки не видны.">
          <PriceRows head={["Изделие", "Цена за м²"]} rows={projects.map((p) => ({
            key: p.id, label: p.name.replace(/^Проекты: /, "").replace(/^./, (first) => first.toUpperCase()), cell: cell(p),
          }))} />
        </Section>
      )}
      {matting.length > 0 && (
        <Section title="Матировка" hint="Доплата к любому стеклу и любому изделию.">
          <PriceRows head={["Рисунок", "Доплата за м²"]} rows={matting.map((p) => ({
            key: p.id,
            label: (
              <span className="material-name-cell">
                <span className={`glass-look glass-look-${MATTING_LOOKS[p.id]}`} aria-hidden="true" />
                <span>{p.name}</span>
              </span>
            ),
            cell: cell(p),
          }))} />
        </Section>
      )}
      {rules.length > 0 && (
        <Section title="Скидка">
          <PriceRows head={["Правило", "Значение"]} rows={rules.map((p) => {
            const threshold = Number(metadataOf(p).threshold_sqm) || 0;
            return { key: p.id, label: threshold ? `${p.name}, больше ${threshold} м²` : p.name, cell: cell(p) };
          })} />
        </Section>
      )}
    </div>
  );
}
