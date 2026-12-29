import { useState } from "react";
import { metadataOf, unitOf, type Group, type Kinds, type Measure, type PartitionType, type Price, type Step } from "./PriceCell";
import { cheaper, number, words } from "./steps";

export type TypeFields = Pick<PartitionType, "name" | "measure" | "note" | "steps" | "own"> & { opening: string; form: string | null };
type Lists = Kinds[Group];
/** One step as it is typed. */
type Draft = { key: number; up_to: string; per_item: string; per_sqm: string; sqm_included: string };

const MEASURES: Record<Measure, string> = {
  none: "Одна цена для любого размера",
  width: "По общей ширине",
  side: "По большей стороне угла",
  area: "По площади стекла",
};
const LIMITS: Record<Measure, string> = { none: "", width: "Ширина до, м", side: "Сторона до, м", area: "Площадь до, м²" };
const NOT_A_NUMBER = "Введите число, например 1,2.";

const typed = (value: number | null | undefined) => (value ? String(value).replace(".", ",") : "");
/** Null: nothing is typed. NaN: it is no number. */
const parsed = (text: string) => {
  const value = text.replace(/\s/g, "").replace(",", ".");
  return value === "" ? null : /^\d*\.?\d+$|^\d+\.$/.test(value) ? Number(value) : NaN;
};

const shown = (own?: Record<string, number>): Record<string, string> => Object.fromEntries(
  Object.entries(own ?? {}).map(([id, amount]) => [id, String(amount).replace(".", ",")]));

/** What the price list does not take, in words. */
function wrongSum(value: number | null): string {
  if (value == null) return "";
  if (Number.isNaN(value)) return NOT_A_NUMBER;
  if (Number(value.toFixed(2)) !== value) return "В сумме может быть не больше двух знаков после запятой.";
  return value > 9999999 ? "Сумма слишком большая. Проверьте, нет ли лишних нулей." : "";
}
function wrongSize(value: number | null): string {
  if (value == null) return "";
  if (Number.isNaN(value)) return NOT_A_NUMBER;
  return Number(value.toFixed(3)) !== value ? "В размере может быть не больше трёх знаков после запятой." : "";
}
const wrongStep = ({ up_to, per_item, per_sqm, sqm_included }: Step) =>
  wrongSize(up_to) || wrongSum(per_item) || wrongSum(per_sqm) || wrongSize(sqm_included)
  || (sqm_included > 100 ? "В цену изделия может входить не больше 100 м²." : "");

export const formsFor = (lists: Lists, opening: string) => lists.forms.filter((form) => form.openings.includes(opening));

/** General surcharges that can count for a type of this group. The handle has a rule of its own. */
export function surchargesFor(prices: Price[], group: Group): Price[] {
  const framed = group === "framed";
  const order = ["glass", "addon", "frame"];
  return prices.filter((p) => (p.category === "glass" ? metadataOf(p).scope === (framed ? "framed" : "frameless")
    : p.category === "frame" || (p.category === "addon" && p.id !== "addon_handle" && (framed || p.id !== "addon_complex_pattern"))))
    .sort((a, b) => order.indexOf(a.category) - order.indexOf(b.category));
}

let keys = 0;
const draftOf = (step?: Step): Draft => ({
  key: ++keys, up_to: typed(step?.up_to), per_item: typed(step?.per_item), per_sqm: typed(step?.per_sqm), sqm_included: typed(step?.sqm_included),
});
const isEmpty = (step: Draft) => !step.up_to.trim() && !step.per_item.trim() && !step.per_sqm.trim();

export default function TypeForm({ group, lists, example, before, prices, busy, onSubmit, onCancel }: {
  group: Group;
  lists: Lists;
  example: string;
  /** Without it the form describes a new type. */
  before?: PartitionType;
  prices: Price[];
  busy: boolean;
  onSubmit: (fields: TypeFields) => void;
  onCancel?: () => void;
}) {
  // The type as it was when its fields were filled.
  const [opened, setOpened] = useState(before);
  const [name, setName] = useState(before?.name ?? "");
  const [note, setNote] = useState(before?.note ?? "");
  const [opening, setOpening] = useState(before?.look.opening ?? "");
  const [form, setForm] = useState(before?.look.form ?? "");
  const [measure, setMeasure] = useState<Measure>(before?.measure ?? "none");
  const [limited, setLimited] = useState(() => (before?.steps ?? []).filter((step) => step.up_to != null).map(draftOf));
  const [rest, setRest] = useState(() => draftOf(before?.steps.find((step) => step.up_to == null)));
  const [repriced, setRepriced] = useState(false);
  const [own, setOwn] = useState(() => shown(before?.own));
  const [issue, setIssue] = useState("");

  // Changed on another device or by the history: what was typed here stays, everything else becomes what it is now.
  if (before && opened && before.updated_at !== opened.updated_at) {
    setOpened(before);
    if (name === opened.name) setName(before.name);
    if (note === opened.note) setNote(before.note);
    if (opening === opened.look.opening && form === (opened.look.form ?? "")) {
      setOpening(before.look.opening);
      setForm(before.look.form ?? "");
    }
    if (!repriced) {
      setMeasure(before.measure);
      setLimited(before.steps.filter((step) => step.up_to != null).map(draftOf));
      setRest(draftOf(before.steps.find((step) => step.up_to == null)));
    }
    const [was, is] = [shown(opened.own), shown(before.own)];
    setOwn(Object.fromEntries([...new Set([...Object.keys(own), ...Object.keys(is)])]
      .map((id) => [id, (own[id] ?? "") === (was[id] ?? "") ? is[id] ?? "" : own[id] ?? ""])));
  }

  const forms = formsFor(lists, opening);
  const chosen = forms.find((one) => one.id === form);
  const measures: Measure[] = chosen?.measures ?? ["none", "area"];
  const counted = measures.includes(measure) ? measure : "none";
  const surcharges = surchargesFor(prices, group);

  const drafts = [...(counted === "none" ? [] : limited.filter((step) => !isEmpty(step))), rest];
  const steps: Step[] = drafts.map((step) => {
    const [up_to, per_item, per_sqm] = [step === rest ? null : parsed(step.up_to), parsed(step.per_item), parsed(step.per_sqm)];
    return { up_to, per_item, per_sqm, sqm_included: per_item && per_sqm ? parsed(step.sqm_included) ?? 0 : 0 };
  });
  const wrong = steps.map(wrongStep).find(Boolean)
    || (steps.slice(0, -1).some((step) => step.up_to == null) ? "Укажите, до какого размера действует ступень." : "");
  const warning = wrong ? "" : cheaper({ measure: counted, steps });

  const choose = (next: Measure) => {
    setRepriced(true);
    // Metres are no square metres: the sums stay, the sizes have to be typed again.
    if ((next === "area") !== (counted === "area")) setLimited(limited.map((step) => ({ ...step, up_to: "" })));
    if (next !== "none" && !limited.length) setLimited([draftOf()]);
    setMeasure(next);
  };
  const change = (step: Draft, fields: Partial<Draft>) => {
    setIssue("");
    setRepriced(true);
    if (step === rest) setRest({ ...rest, ...fields });
    else setLimited(limited.map((one) => (one === step ? { ...one, ...fields } : one)));
  };

  const field = (step: Draft, key: "up_to" | "per_item" | "per_sqm" | "sqm_included", label: string) => (
    <input className="form-input" inputMode="decimal" autoComplete="off" aria-label={label} name={key} value={step[key]}
      onChange={(e) => change(step, { [key]: e.target.value })} />
  );
  const row = (step: Draft, i: number) => {
    const last = step === rest;
    const place = counted === "none" ? "" : last ? ", больше последнего размера" : `, ступень ${i + 1}`;
    return (
      <div className="step-row" role="group" aria-label={last ? "Остальные размеры" : `Ступень ${i + 1}`} key={step.key}>
        {counted !== "none" && (last ? <span className="step-rest">{limited.length ? "Больше" : "Любая"}</span> : field(step, "up_to", `${LIMITS[counted]}, ступень ${i + 1}`))}
        {field(step, "per_item", `За изделие, $${place}`)}
        {field(step, "per_sqm", `За м², $${place}`)}
        {counted !== "none" && (last ? <span /> : (
          <button className="step-remove" type="button" aria-label={`Убрать ступень ${i + 1}`} onClick={() => { setRepriced(true); setLimited(limited.filter((one) => one !== step)); }}>×</button>
        ))}
        {step.per_item.trim() && step.per_sqm.trim() && (
          <label className="step-included">
            <span>Сколько м² уже входит в цену изделия</span>
            {field(step, "sqm_included", `Сколько м² входит${place}`)}
          </label>
        )}
      </div>
    );
  };

  // The owner opens a type to change its price, and he begins a new one with its name.
  const look = (
    <>
      <label className="form-group">
        <span className="form-label">Название</span>
        <input className="form-input" name="name" maxLength={100} value={name} onChange={(e) => setName(e.target.value)} placeholder={example} required />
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
        <select className="form-select" name="form" value={chosen?.id ?? ""} onChange={(e) => setForm(e.target.value)}>
          <option value="">Любая</option>
          {forms.map((one) => <option key={one.id} value={one.id}>{one.name}</option>)}
        </select>
      </label>
    </>
  );
  const sums = (
    <>
      <label className="form-group">
        <span className="form-label">От чего зависит цена</span>
        <select className="form-select" name="measure" value={counted} onChange={(e) => choose(e.target.value as Measure)}>
          {measures.map((one) => <option key={one} value={one}>{MEASURES[one]}</option>)}
        </select>
        {!chosen && <span className="form-hint">Чтобы считать по ширине, выберите форму.</span>}
      </label>
      <fieldset className={counted === "none" ? "steps is-single" : "steps"}>
        <legend className="form-label">Цена</legend>
        <div className="step-row step-head" aria-hidden="true">
          {counted !== "none" && <span>{LIMITS[counted]}</span>}
          <span>За изделие, $</span>
          <span>За м², $</span>
          {counted !== "none" && <span />}
        </div>
        {counted !== "none" && limited.map(row)}
        {row(rest, limited.length)}
        {counted !== "none" && (
          <button className="btn btn-secondary btn-sm" type="button" onClick={() => { setRepriced(true); setLimited([...limited, draftOf()]); }}>Добавить размер</button>
        )}
        <p className="form-hint">Заполните одну сумму или обе. Пустая строка означает, что цену назовёт мастер.</p>
      </fieldset>
    </>
  );

  return (
    <form className="form-grid type-form" onSubmit={(event) => {
      event.preventDefault();
      const extras = Object.entries(own).filter(([id]) => surcharges.some((p) => p.id === id)).map(([id, text]) => [id, parsed(text)] as const)
        .filter(([, amount]) => amount != null);
      const failed = wrong || extras.map(([, amount]) => wrongSum(amount)).find(Boolean) || "";
      setIssue(failed);
      if (failed) return;
      onSubmit({
        name: name.trim(), opening, form: chosen?.id ?? null, measure: counted, note: note.trim(),
        steps, own: Object.fromEntries(extras) as Record<string, number>,
      });
    }}>
      {before ? <>{sums}{look}</> : <>{look}{sums}</>}
      <label className="form-group type-wide">
        <span className="form-label">Заметка для себя, бот её не пересказывает</span>
        <input className="form-input" name="note" maxLength={300} value={note} onChange={(e) => setNote(e.target.value)} placeholder="Фурнитура, толщина стекла" />
      </label>
      {surcharges.length > 0 && (
        <details className="type-wide">
          <summary>Свои доплаты этого изделия{Object.values(own).some((text) => text.trim()) ? " (есть)" : ""}</summary>
          <p className="form-hint">Пустое поле: доплата общая, как в разделах выше и ниже. Ноль: у этого изделия без доплаты.</p>
          <div className="form-grid">
            {surcharges.map((p) => (
              <label className="form-group" key={p.id}>
                <span className="form-label">{p.name}, {unitOf(p)}</span>
                <input className="form-input" inputMode="decimal" autoComplete="off" name={`own:${p.id}`} value={own[p.id] ?? ""}
                  placeholder={metadataOf(p).unset ? "Общая: цену называет мастер" : `Общая: ${number(Number(p.amount))}`}
                  onChange={(e) => { setIssue(""); setOwn({ ...own, [p.id]: e.target.value }); }} />
              </label>
            ))}
          </div>
        </details>
      )}
      <div className="type-wide type-words">
        <p><span className="form-label">Бот скажет так</span>{wrong || words({ measure: counted, steps })}</p>
        {warning && <p className="inline-draft-hint">{warning}</p>}
      </div>
      {issue && <p className="error-banner type-wide" role="alert">{issue}</p>}
      <div className="type-buttons type-wide">
        <button className="btn btn-primary" disabled={busy}>{busy ? "Сохранение…" : before ? "Сохранить" : "Добавить"}</button>
        {onCancel && <button className="btn btn-secondary" type="button" disabled={busy} onClick={onCancel}>Отмена</button>}
      </div>
    </form>
  );
}
