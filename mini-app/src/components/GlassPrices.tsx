import type { ReactNode } from "react";
import type { Price } from "./PriceTable";

type Kind = { look: string; id?: string; name?: string; hint?: string };

/** Every kind of glass the company works with. The pictures help to tell similar names apart. */
const GROUPS: { title: string; hint: string; kinds: Kind[] }[] = [
  {
    title: "Цвет и фактура",
    hint: "Доплата к прозрачному стеклу для душевых, цельного стекла и распашных дверей. В раздвижных и стационарных в профиле серое и бронза идут по цене прозрачного, у рифлёного своя ставка ниже.",
    kinds: [
      { look: "clear", name: "Прозрачное", hint: "входит в цену изделия" },
      { look: "gray", id: "glass_gray" },
      { look: "bronze", id: "glass_bronze" },
      { look: "fluted", id: "glass_fluted" },
    ],
  },
  {
    title: "Матировка",
    hint: "Доплата к любому стеклу и любому изделию.",
    kinds: [
      { look: "solid", id: "addon_matting_solid" },
      { look: "band", id: "addon_matting_band" },
      { look: "fade", id: "addon_matting_stripes" },
      { look: "lines", id: "addon_matting_lines" },
      { look: "pattern", id: "addon_matting_logo" },
    ],
  },
];

const OWN_ROWS = new Set(GROUPS.flatMap((group) => group.kinds.map((kind) => kind.id)));

export const isGlassPrice = (price: Price) => OWN_ROWS.has(price.id);

export default function GlassPrices({ prices, edit }: { prices: Price[]; edit: (price: Price) => ReactNode }) {
  const byId = new Map(prices.map((price) => [price.id, price]));
  if (!prices.some(isGlassPrice)) return null;
  return (
    <>
      {GROUPS.map((group) => (
        <section className="pricing-section" key={group.title}>
          <h3 className="pricing-section-title">Стекло: {group.title.toLowerCase()}</h3>
          <p className="pricing-section-hint">{group.hint}</p>
          <div className="table-card">
            <table className="data-table price-edit-table">
              <thead>
                <tr>
                  <th className="table-header">Вид стекла</th>
                  <th className="table-header text-right">Доплата за м²</th>
                </tr>
              </thead>
              <tbody>
                {group.kinds.map((kind) => {
                  const price = kind.id ? byId.get(kind.id) : undefined;
                  if (kind.id && !price) return null;
                  return (
                    <tr key={kind.look}>
                      <td>
                        <span className="material-name-cell">
                          <span className={`glass-look glass-look-${kind.look}`} aria-hidden="true" />
                          <span>{price?.name ?? kind.name}</span>
                        </span>
                      </td>
                      <td className="mono text-right">
                        {price ? edit(price) : <span className="text-muted glass-included">{kind.hint}</span>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      ))}
    </>
  );
}
