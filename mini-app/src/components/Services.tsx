import { apiPatch, apiPost } from "../api/client";
import { metadataOf, type Price, type PriceList } from "./PriceCell";
import { PriceRows, Section, usePriceRows } from "./PriceRows";
import { isMatting, isPattern } from "./PriceTable";

const UNITS = { order: "за заказ", piece: "за штуку", sqm: "за м²" };
const MODES = { ask: "По просьбе клиента", always: "В каждом расчёте" };
const options = (names: Record<string, string>) => Object.entries(names).map(([id, label]) => <option key={id} value={id}>{label}</option>);

/** Hardware and services. All of them are a part of the sum that the client gets. */
export default function Services(list: PriceList) {
  const { busy, run, answerAt, row } = usePriceRows(list);
  const shown = list.prices.filter((p) => p.category === "service" || (p.category === "addon" && !isMatting(p) && !isPattern(p)));
  const patch = (price: Price, fields: Record<string, unknown>) => void run(price.id, async () => {
    list.onPriceSaved(await apiPatch<Price>(`/api/pricing/services/${price.id}`, list.initData, fields));
    return "Сохранено.";
  });

  return (
    <Section title="Услуги и фурнитура" hint="Всё отсюда входит в сумму клиента: сразу или когда клиент попросит об услуге.">
      <PriceRows prices={shown} row={(p) => {
        if (p.category !== "service") {
          return row(p, {
            constant: true,
            about: p.id === "addon_handle" ? "Для раздвижных перегородок в профиле. В остальные цены ручка уже входит." : undefined,
          });
        }
        const meta = metadataOf(p);
        return row(p, {
          children: (
            <>
              <select className="form-select" aria-label={`Единица · ${p.name}`} value={String(meta.unit)} disabled={busy}
                onChange={(e) => patch(p, { unit: e.target.value })}>{options(UNITS)}</select>
              <select className="form-select" aria-label={`Когда считать · ${p.name}`} value={String(meta.mode)} disabled={busy}
                onChange={(e) => patch(p, { mode: e.target.value })}>{options(MODES)}</select>
              <details>
                <summary>Изменить название</summary>
                <form className="material-form" onSubmit={(event) => {
                  event.preventDefault();
                  patch(p, { name: String(new FormData(event.currentTarget).get("name")).trim() });
                }}>
                  <input className="form-input" name="name" defaultValue={p.name} maxLength={100} required aria-label={`Название · ${p.name}`} />
                  <button className="btn btn-primary btn-sm" disabled={busy}>Сохранить</button>
                </form>
              </details>
            </>
          ),
        });
      }} />
      <details className="table-card pricing-add-card">
        <summary>Добавить услугу</summary>
        <form className="form-grid" onSubmit={(e) => {
          e.preventDefault();
          const form = e.currentTarget;
          const fields = new FormData(form);
          void run("new", async () => {
            list.onPriceSaved(await apiPost<Price>("/api/pricing/prices", list.initData, {
              name: fields.get("name"), amount: Number(fields.get("amount")), unit: fields.get("unit"), mode: fields.get("mode"),
            }));
            form.reset();
            return "Услуга добавлена. Бот уже считает с ней.";
          });
        }}>
          <input className="form-input" name="name" placeholder="Название, например монтаж" maxLength={100} required />
          <input className="form-input" type="number" name="amount" min="0" step="0.01" placeholder="Цена, $" required />
          <select className="form-select" name="unit" aria-label="Единица">{options(UNITS)}</select>
          <select className="form-select" name="mode" aria-label="Когда считать">{options(MODES)}</select>
          <button className="btn btn-primary" disabled={busy}>Добавить</button>
        </form>
        {answerAt("new")}
      </details>
    </Section>
  );
}
