import { useState } from "react";
import { ApiError, apiPatch, apiPost, type ApiAuth } from "../api/client";
import { metadataOf, usePriceCells, type Price } from "./PriceCell";

const UNITS = { sqm: "за м²", piece: "за штуку" };
const units = Object.entries(UNITS).map(([id, label]) => <option key={id} value={id}>{label}</option>);

/** Kinds of showers in the words of the owner. The bot does not count with them yet, and the page says so. */
export default function Showers({ initData, prices, onPriceSaved, onAdded, onRefused }: {
  initData: ApiAuth;
  prices: Price[];
  onPriceSaved: (price: Price) => void;
  onAdded: (price: Price) => void;
  /** Somebody else could have changed the list, or an answer was lost on the way: read it again. */
  onRefused: () => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  /** The answer stands where the owner pressed the button: in the row or above the form. */
  const [answer, setAnswer] = useState({ at: "", text: "", bad: false });
  const { cell, problem } = usePriceCells(initData, onPriceSaved);
  const own = prices.filter((p) => p.category === "shower");

  async function run(at: string, work: () => Promise<string>) {
    if (busy) return;
    setBusy(true);
    setAnswer({ at: "", text: "", bad: false });
    try { setAnswer({ at, text: await work(), bad: false }); }
    catch (error) {
      const known = error instanceof ApiError && /[а-яё]/i.test(error.detail);
      setAnswer({ at, text: known ? error.detail : "Не удалось сохранить душевую. Проверьте список и повторите попытку.", bad: true });
      await onRefused().catch(() => undefined);
    } finally { setBusy(false); }
  }
  const patch = (price: Price, fields: Record<string, unknown>, text: string) => void run(price.id, async () => {
    onPriceSaved(await apiPatch<Price>(`/api/pricing/showers/${price.id}`, initData, fields));
    return text;
  });
  const answerAt = (at: string) => answer.at === at && (
    <p className={answer.bad ? "error-banner" : "info-banner"} role={answer.bad ? "alert" : "status"}>{answer.text}</p>
  );

  return (
    <div className="shower-list">
      <h4 className="shower-list-title">Ваши виды душевых</h4>
      <p className="pricing-section-hint">
        Впишите все душевые, которые делаете, и цену каждой. Бот по этому списку пока не считает: сначала сверим его с видами, которые бот умеет рисовать.
      </p>
      {problem && <div className="error-banner" role="alert">{problem}</div>}
      {own.map((p) => {
        const meta = metadataOf(p);
        const off = p.is_active === false;
        return (
          <article className={off ? "table-card service-row is-off" : "table-card service-row"} key={p.id}>
            <div className="shower-name">
              <strong>{p.name}</strong>
              {meta.note ? <p>{String(meta.note)}</p> : null}
            </div>
            <span className="mono">{cell(p)}</span>
            <select className="form-select" aria-label={`Единица · ${p.name}`} value={String(meta.unit)} disabled={busy}
              onChange={(e) => patch(p, { unit: e.target.value }, "Изменение сохранено.")}>
              {units}
            </select>
            <button className="btn btn-secondary btn-sm" type="button" disabled={busy}
              onClick={() => patch(p, { is_active: off }, off ? `«${p.name}» снова в списке.` : `«${p.name}» убрана. Её можно вернуть.`)}>
              {off ? "Вернуть" : "Убрать"}
            </button>
            <details className="shower-edit">
              <summary>Изменить название и описание</summary>
              <form className="material-form" onSubmit={(event) => {
                event.preventDefault();
                const fields = new FormData(event.currentTarget);
                const now = { name: String(fields.get("name")), note: String(fields.get("note")) };
                const before = { name: p.name, note: String(meta.note ?? "") };
                // Only what was edited here: the other field could have been changed on another device.
                patch(p, { ...(now.name !== before.name && { name: now.name }), ...(now.note !== before.note && { note: now.note }) }, "Изменение сохранено.");
              }}>
                <input className="form-input" name="name" defaultValue={p.name} maxLength={100} required aria-label={`Название · ${p.name}`} />
                <textarea className="form-input" name="note" defaultValue={String(meta.note ?? "")} maxLength={300} rows={2} aria-label={`Описание · ${p.name}`} />
                <button className="btn btn-primary btn-sm" disabled={busy}>Сохранить</button>
              </form>
            </details>
            {answerAt(p.id)}
          </article>
        );
      })}
      {answerAt("new")}
      <details className="table-card pricing-add-card">
        <summary>Добавить вид душевой</summary>
        <form className="form-grid" onSubmit={(event) => {
          event.preventDefault();
          const form = event.currentTarget;
          const fields = new FormData(form);
          const amount = String(fields.get("amount") ?? "").trim().replace(",", ".");
          void run("new", async () => {
            const made = await apiPost<Price>("/api/pricing/showers", initData, {
              name: fields.get("name"), note: fields.get("note"), unit: fields.get("unit"), amount: amount === "" ? null : Number(amount),
            });
            onAdded(made);
            form.reset();
            return `«${made.name}» добавлена в список.`;
          });
        }}>
          <label className="form-group">
            <span className="form-label">Название</span>
            <input className="form-input" name="name" maxLength={100} placeholder="Например, угловая с двумя раздвижными дверями" required />
          </label>
          <label className="form-group">
            <span className="form-label">Описание, если нужно</span>
            <input className="form-input" name="note" maxLength={300} placeholder="Форма, как открывается, фурнитура, толщина стекла" />
          </label>
          <label className="form-group">
            <span className="form-label">Цена, $</span>
            <input className="form-input" type="number" name="amount" min="0" step="0.01" placeholder="Можно указать позже" />
          </label>
          <label className="form-group">
            <span className="form-label">Цена указана</span>
            <select className="form-select" name="unit">{units}</select>
          </label>
          <button className="btn btn-primary" disabled={busy}>{busy ? "Сохранение…" : "Добавить"}</button>
        </form>
      </details>
    </div>
  );
}
