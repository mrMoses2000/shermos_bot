import { useState } from "react";
import { apiPatch, apiPost } from "../api/client";
import { metadataOf, type Group, type Kinds, type Price, type PriceList } from "./PriceCell";
import { changed, PriceRows, Section, usePriceRows } from "./PriceRows";

type Lists = Kinds[Group];
type Fields = { name: string; opening: string; form: string | null; unit: string; note: string };

export const GROUPS: Record<Group, { title: string; hint: string; example: string }> = {
  framed: {
    title: "Перегородки в профиле",
    hint: "Цена с прозрачным стеклом и чёрным профилем. Доплаты за другое стекло и цвет прибавятся сами.",
    example: "Например, раздвижная вдоль стены",
  },
  glass: { title: "Цельное стекло", hint: "Цена вместе с фурнитурой.", example: "Например, офисная с двумя дверями" },
  shower: { title: "Душевые", hint: "Цена вместе с фурнитурой.", example: "Например, угловая с двумя дверями" },
};

/** Products of a group in the order of the ways they open, the general row before the owner's own ones. */
export function productsOf(prices: Price[], group: Group, lists: Lists): Price[] {
  const place = (p: Price) => 2 * lists.openings.findIndex((one) => one.id === p.look?.opening) + Number(p.category === "product");
  return prices.filter((p) => p.look?.group === group).sort((a, b) => place(a) - place(b));
}

export const formsFor = (lists: Lists, opening: string) => lists.forms.filter((form) => form.openings.includes(opening));

function ProductForm({ lists, example, before, busy, onSubmit }: {
  lists: Lists;
  example: string;
  /** What the row says now. Without it the form adds a new row and asks for the price too. */
  before?: Fields;
  busy: boolean;
  onSubmit: (fields: Fields, amount: number | null) => void;
}) {
  const [opening, setOpening] = useState(before?.opening ?? "");
  const [form, setForm] = useState(before?.form ?? "");
  const forms = formsFor(lists, opening);
  const chosen = forms.some((one) => one.id === form) ? form : "";

  return (
    <form className="form-grid" onSubmit={(event) => {
      event.preventDefault();
      const fields = new FormData(event.currentTarget);
      const text = (key: string) => String(fields.get(key) ?? "").trim();
      onSubmit({ name: text("name"), opening, form: chosen || null, unit: text("unit"), note: text("note") },
        text("amount") === "" ? null : Number(text("amount").replace(",", ".")));
    }}>
      <label className="form-group">
        <span className="form-label">Название</span>
        <input className="form-input" name="name" maxLength={100} defaultValue={before?.name} placeholder={example} required />
      </label>
      <label className="form-group">
        <span className="form-label">Как открывается</span>
        <select className="form-select" name="opening" value={opening} onChange={(e) => setOpening(e.target.value)} required>
          <option value="" disabled>Выберите</option>
          {lists.openings.map((one) => <option key={one.id} value={one.id}>{one.name}</option>)}
        </select>
      </label>
      <label className="form-group">
        <span className="form-label">Форма</span>
        <select className="form-select" name="form" value={chosen} onChange={(e) => setForm(e.target.value)}>
          <option value="">Любая</option>
          {forms.map((one) => <option key={one.id} value={one.id}>{one.name}</option>)}
        </select>
      </label>
      {!before && (
        <label className="form-group">
          <span className="form-label">Цена, $</span>
          <input className="form-input" type="number" name="amount" min="0" step="0.01" placeholder="Пусто: цену назовёт мастер" />
        </label>
      )}
      <label className="form-group">
        <span className="form-label">За что цена</span>
        <select className="form-select" name="unit" defaultValue={before?.unit}>
          <option value="sqm">за м²</option>
          <option value="piece">за изделие</option>
        </select>
      </label>
      <label className="form-group">
        <span className="form-label">Заметка, если нужна</span>
        <input className="form-input" name="note" maxLength={300} defaultValue={before?.note} placeholder="Фурнитура, толщина стекла" />
      </label>
      <button className="btn btn-primary" disabled={busy}>{busy ? "Сохранение…" : before ? "Сохранить" : "Добавить"}</button>
    </form>
  );
}

/** One group of products: the rows of the printed list and the owner's own ones among them. */
export default function Products({ group, kinds, ...list }: PriceList & { group: Group; kinds: Kinds }) {
  const { busy, run, answerAt, row } = usePriceRows(list);
  const [added, setAdded] = useState(0);
  const { title, hint, example } = GROUPS[group];
  const lists = kinds[group];
  const nameOf = (names: { id: string; name: string }[], id?: string | null) => names.find((one) => one.id === id)?.name;

  return (
    <Section title={title} hint={hint}>
      <PriceRows prices={productsOf(list.prices, group, lists)} row={(p) => {
        if (p.category !== "product" || !p.look) return row(p);
        const meta = metadataOf(p);
        const before = { name: p.name, opening: p.look.opening, form: p.look.form ?? null, unit: String(meta.unit), note: String(meta.note ?? "") };
        return row(p, {
          about: [nameOf(lists.openings, before.opening), nameOf(lists.forms, before.form), before.note].filter(Boolean).join(" · ")
            + (before.opening === "other" ? ". Укажите, как открывается, и бот сможет считать сам." : ""),
          children: (
            <details>
              <summary>Изменить</summary>
              <ProductForm key={JSON.stringify(before)} lists={lists} example={example} before={before} busy={busy} onSubmit={(now) => void run(p.id, async () => {
                const fields = changed(before, now);
                if (Object.keys(fields).length === 0) return "Ничего не изменилось.";
                list.onPriceSaved(await apiPatch<Price>(`/api/pricing/products/${p.id}`, list.initData, fields));
                return "Сохранено.";
              })} />
            </details>
          ),
        });
      }} />
      <details className="table-card pricing-add-card">
        <summary>Добавить вид</summary>
        <ProductForm key={added} lists={lists} example={example} busy={busy} onSubmit={(fields, amount) => void run("new", async () => {
          const made = await apiPost<Price>("/api/pricing/products", list.initData, { ...fields, group, amount });
          list.onPriceSaved(made);
          setAdded(added + 1);
          return `«${made.name}» теперь в прайсе. Бот уже знает об этом виде.`;
        })} />
        {answerAt("new")}
      </details>
    </Section>
  );
}
