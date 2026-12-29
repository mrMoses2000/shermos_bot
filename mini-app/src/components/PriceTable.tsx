import PartitionTypes, { GROUPS, type TypeList } from "./PartitionTypes";
import { metadataOf, type Group, type Kinds, type Price } from "./PriceCell";
import { PriceRows, Section, usePriceRows } from "./PriceRows";

const MATTING = "addon_matting_";
export const isMatting = (price: Price) => price.id.startsWith(MATTING);
export const isPattern = (price: Price) => price.id === "addon_complex_pattern";

/** Types of partitions, matting and the discount. Glass, profile and services have their own blocks. */
export default function PriceTable({ kinds, types, onTypeSaved, ...list }: TypeList & { kinds: Kinds }) {
  const { row } = usePriceRows(list);
  const finishes = list.prices.filter((p) => isMatting(p) || isPattern(p));
  const projects = list.prices.filter((p) => p.category === "project");
  const discounts = list.prices.filter((p) => p.category === "discount");

  return (
    <div className="pricing-stack">
      <p className="section-subtitle">
        У каждого изделия своя цена: за штуку, за м² или обе сразу, одна или по размерам. Если заказу подходят несколько
        изделий, бот берёт самое точное: сначала смотрит на форму, потом на число створок. Пока цены нет, бот говорит,
        что её назовёт мастер после замера.
      </p>
      {(Object.keys(GROUPS) as Group[]).map((group) => (
        <PartitionTypes key={group} group={group} kinds={kinds} types={types} onTypeSaved={onTypeSaved} {...list} />
      ))}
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
