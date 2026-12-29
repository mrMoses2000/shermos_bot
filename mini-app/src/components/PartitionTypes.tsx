import { useState } from "react";
import { apiPost, apiPut } from "../api/client";
import type { Group, Kinds, PartitionType, PriceList } from "./PriceCell";
import { PriceRows, Section, usePriceRows } from "./PriceRows";
import { ladder } from "./steps";
import TypeForm from "./TypeForm";

export type TypeList = PriceList & { types: PartitionType[]; onTypeSaved: (type: PartitionType) => void };

export const GROUPS: Record<Group, { title: string; hint: string; example: string }> = {
  framed: {
    title: "Перегородки в профиле",
    hint: "Цена с прозрачным стеклом. Доплаты за другое стекло и за цвет профиля прибавятся сами.",
    example: "Например, раздвижная вдоль стены",
  },
  glass: { title: "Цельное стекло", hint: "Цена вместе с фурнитурой.", example: "Например, офисная с двумя дверями" },
  shower: { title: "Душевые", hint: "Цена вместе с фурнитурой.", example: "Например, угловая с двумя дверями" },
  bath: { title: "Душевые на ванну", hint: "Стоят на борту ванны. Цена вместе с фурнитурой.", example: "Например, шторка с одной дверью" },
};

/** Types of a group in the order of the ways they open. */
export function typesOf(types: PartitionType[], group: Group, lists: Kinds[Group]): PartitionType[] {
  const place = (type: PartitionType) => lists.openings.findIndex((one) => one.id === type.look.opening);
  return types.filter((type) => type.look.group === group).sort((a, b) => place(a) - place(b));
}

/** One group of partitions: what is sold, what it costs by size, and a form for each. */
export default function PartitionTypes({ group, kinds, types, onTypeSaved, ...list }: TypeList & { group: Group; kinds: Kinds }) {
  const { busy, run, answerAt } = usePriceRows(list);
  const [editing, setEditing] = useState<string[]>([]);  // Several at once: what is typed in one stays when another is opened.
  const [added, setAdded] = useState(0);
  const { title, hint, example } = GROUPS[group];
  const lists = kinds[group];
  const form = { group, lists, example, prices: list.prices, busy };
  const close = (id: string) => setEditing((open) => open.filter((one) => one !== id));
  const nameOf = (names: { id: string; name: string }[], id?: string | null) => names.find((one) => one.id === id)?.name;

  return (
    <Section title={title} hint={hint}>
      <PriceRows prices={typesOf(types, group, lists)} row={(type) => {
        const off = type.is_active === false;
        const prices = ladder(type);
        const about = [nameOf(lists.openings, type.look.opening), nameOf(lists.forms, type.look.form), type.note, Object.keys(type.own).length > 0 && "свои доплаты"]
          .filter((text) => text && text !== type.name);
        const priced = type.steps.some((step) => step.per_item || step.per_sqm);
        return (
          <article className={off ? "price-row type-row is-off" : "price-row type-row"} key={type.id}>
            <div className="price-name">
              <strong>{type.name}</strong>
              {about.length > 0 && <p>{about.join(" · ")}</p>}
              {type.look.opening === "other" && <p>Укажите, как открывается, и бот сможет считать сам.</p>}
            </div>
            <ul className={prices.length > 1 ? "type-ladder" : "type-ladder is-single"}>
              {prices.map(({ size, sum }) => <li key={size}>{size && <span>{size}</span>}<b>{sum}</b></li>)}
            </ul>
            <div className="type-actions">
              <button className="price-switch" type="button" disabled={busy} aria-expanded={editing.includes(type.id)} aria-label={`Изменить: ${type.name}`}
                onClick={() => (editing.includes(type.id) ? close(type.id) : setEditing([...editing, type.id]))}>{priced ? "Изменить" : "Указать цену"}</button>
              <button className="price-switch" type="button" disabled={busy} aria-label={`${off ? "Вернуть" : "Убрать"}: ${type.name}`}
                onClick={() => void run(type.id, async () => {
                  onTypeSaved(await apiPost<PartitionType>(`/api/pricing/types/${type.id}/active`, list.initData, { is_active: off }));
                  return off ? "Бот снова это предлагает." : "Бот это больше не предлагает. Можно вернуть.";
                })}>{off ? "Вернуть" : "Убрать"}</button>
            </div>
            {editing.includes(type.id) && (
              <TypeForm {...form} before={type} onCancel={() => close(type.id)} onSubmit={(fields) => void run(type.id, async () => {
                const saved = await apiPut<PartitionType>(`/api/pricing/types/${type.id}`, list.initData, { ...fields, expected_version: type.updated_at });
                onTypeSaved(saved);
                close(type.id);
                const counts = saved.is_active !== false && saved.look.opening !== "other" && saved.steps.some((step) => step.per_item || step.per_sqm);
                return counts ? "Сохранено. Бот уже считает по этой цене." : "Сохранено.";
              })} />
            )}
            {answerAt(type.id)}
          </article>
        );
      }} />
      <details className="table-card pricing-add-card">
        <summary>Добавить изделие</summary>
        <TypeForm key={added} {...form} onSubmit={(fields) => void run("new", async () => {
          const made = await apiPost<PartitionType>("/api/pricing/types", list.initData, { ...fields, group });
          onTypeSaved(made);
          setAdded(added + 1);
          return `«${made.name}» теперь в прайсе. Бот уже знает об этом изделии.`;
        })} />
        {answerAt("new")}
      </details>
    </Section>
  );
}
