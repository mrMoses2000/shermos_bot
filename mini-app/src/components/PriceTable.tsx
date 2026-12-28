import { metadataOf, type Group, type Kinds, type Price, type PriceList } from "./PriceCell";
import { PriceRows, Section, usePriceRows } from "./PriceRows";
import Products, { GROUPS } from "./Products";

const MATTING = "addon_matting_";
export const isMatting = (price: Price) => price.id.startsWith(MATTING);
export const isPattern = (price: Price) => price.id === "addon_complex_pattern";

/** Rates of the products, matting and the discount. Glass, profile and services have their own blocks. */
export default function PriceTable({ kinds, ...list }: PriceList & { kinds: Kinds }) {
  const { row } = usePriceRows(list);
  const finishes = list.prices.filter((p) => isMatting(p) || isPattern(p));
  const projects = list.prices.filter((p) => p.category === "project");
  const discounts = list.prices.filter((p) => p.category === "discount");

  return (
    <div className="pricing-stack">
      <p className="section-subtitle">
        Если заказу подходят несколько строк, бот берёт самую точную: сначала смотрит на форму, потом на число створок.
        Пока цены нет, бот говорит, что её назовёт мастер после замера.
      </p>
      {(Object.keys(GROUPS) as Group[]).map((group) => <Products key={group} group={group} kinds={kinds} {...list} />)}
      {finishes.length > 0 && (
        <Section title="Матировка и рисунок" hint="Доплата к цене изделия. Сложный рисунок вставок бывает только в перегородках с профилем.">
          <PriceRows prices={finishes} row={(p) => row(p, {
            sample: isMatting(p) && <span className={`glass-look glass-look-${p.id.slice(MATTING.length)}`} aria-hidden="true" />,
          })} />
        </Section>
      )}
      {projects.length > 0 && (
        <Section title="Проекты дизайнеров" hint="Эти цены только для смет по чертежам. В переписке с клиентами бот их не использует: там действуют цены выше.">
          <PriceRows prices={projects} row={(p) => row(p, {
            name: p.name.replace(/^Проекты: /, "").replace(/^./, (first) => first.toUpperCase()), constant: true,
          })} />
        </Section>
      )}
      {discounts.length > 0 && (
        <Section title="Скидка">
          <PriceRows prices={discounts} row={(p) => [
            row(p, { constant: true }),
            metadataOf(p).threshold_sqm != null && row(p, { name: "Действует, когда площадь больше", field: "threshold_sqm", constant: true }),
          ]} />
        </Section>
      )}
    </div>
  );
}
