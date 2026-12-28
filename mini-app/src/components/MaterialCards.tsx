import { useState, type FormEvent, type ReactNode } from "react";
import { apiPatch, apiPost } from "../api/client";
import { colorToHex, hexOf, hexToColor, ralOf } from "../color";
import { metadataOf, type Material, type PriceList } from "./PriceCell";
import { changed, Section, usePriceRows } from "./PriceRows";

const TEXT = {
  glass: {
    title: "Стекло",
    hint: "Доплата прибавляется к цене изделия за каждый м². «В перегородках с профилем» считается и для раздвижных, и для распашных. Матовые полосы и рисунок на прозрачном стекле ищите ниже, в разделе «Матировка и рисунок».",
    add: "Добавить стекло",
    example: "Например, синее",
    alpha: 0.3,
  },
  frame: {
    title: "Цвет профиля",
    hint: "Наценка в процентах к цене изделия. Цвет виден на картинке, которую получает клиент.",
    add: "Добавить цвет профиля",
    example: "Например, графит",
    alpha: 1,
  },
};

const LOOKS: Record<Material["kind"], Record<string, string>> = {
  glass: { clear: "Гладкое", fluted: "Рифлёное", matte: "Матовое" },
  frame: { matte: "Матовый", gloss: "Глянцевый", metal: "Металл" },
};

const SCOPES: Record<string, string> = { framed: "В перегородках с профилем", frameless: "В душевых и цельном стекле" };

/** The picker and the code are one value. Until the owner chooses, there is no colour. */
function ColorField({ hex }: { hex?: string }) {
  const [code, setCode] = useState((hex && ralOf(hex)) ?? hex?.toUpperCase() ?? "");
  const found = hexOf(code);
  const ral = found && ralOf(found);
  return (
    <div className="form-group">
      <span className="form-label">Код цвета</span>
      <span className="color-field">
        <input type="color" className={found ? undefined : "is-empty"} value={found ?? "#808080"} aria-label="Выбрать цвет"
          onChange={(e) => setCode(e.target.value.toUpperCase())} />
        <input className="form-input" name="code" aria-label="Код цвета" value={code} placeholder="RAL 7016 или #373F43" autoComplete="off" spellCheck={false}
          onChange={(e) => setCode(e.target.value)} />
      </span>
      {ral && <span className="form-hint">{ral}, {found.toUpperCase()}</span>}
    </div>
  );
}

function LookField({ kind, look }: { kind: Material["kind"]; look?: string }) {
  return (
    <label className="form-group">
      <span className="form-label">Поверхность</span>
      <select className="form-select" name="look" defaultValue={look}>
        {Object.entries(LOOKS[kind]).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
      </select>
    </label>
  );
}

function typed(fields: FormData) {
  const code = String(fields.get("code")).trim();
  const hex = hexOf(code);
  if (!hex) {
    throw new Error(code ? `Кода «${code}» нет. Введите номер RAL, например 7016, или шесть знаков, например #373F43.`
      : "Выберите цвет или введите его код, например RAL 7016.");
  }
  return { name: String(fields.get("name")).trim(), look: String(fields.get("look")), hex };
}

export default function MaterialCards({ kind, materials, ...list }: PriceList & { kind: Material["kind"]; materials: Material[] }) {
  const { busy, run, answerAt, cell } = usePriceRows(list);
  const [added, setAdded] = useState(0);
  const text = TEXT[kind];

  /** The change is already saved when the lists are read again: if they do not come, it is still no failed save. */
  const save = (at: string, work: () => Promise<string>) => void run(at, async () => {
    const message = await work();
    return list.reload().then(() => message, () => `${message} Список на экране пока старый, обновите страницу.`);
  });

  const change = (event: FormEvent<HTMLFormElement>, m: Material, before: ReturnType<typeof typed>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    save(m.id, async () => {
      const { hex, ...fields } = changed(before, typed(form));
      if (!hex && Object.keys(fields).length === 0) return "Ничего не изменилось.";
      await apiPatch(`/api/pricing/materials/${m.id}`, list.initData, {
        ...fields, ...(hex && { color: hexToColor(hex, m.color?.[3] ?? text.alpha) }),
      });
      return hex || fields.look ? "Сохранено. Новые картинки будут уже такими." : "Сохранено.";
    });
  };

  const add = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const amount = (key: string) => {
      const value = String(fields.get(key) ?? "").trim().replace(",", ".");
      return value === "" ? null : Number(value);
    };
    save("new", async () => {
      const { hex, ...about } = typed(fields);
      const made = await apiPost<Material & { _restored?: boolean }>("/api/pricing/materials", list.initData, {
        kind, ...about, color: hexToColor(hex, text.alpha),
        ...(kind === "glass" ? { framed: amount("framed"), frameless: amount("frameless") } : { percent: amount("percent") }),
      });
      setAdded((n) => n + 1);
      return made._restored ? `«${made.name}» снова в продаже. Если цену вы не ввели, осталась прежняя: проверьте её в карточке.`
        : `«${made.name}» в продаже. Бот уже предлагает его клиентам.`;
    });
  };

  const pricesOf = (m: Material): ReactNode => {
    const own = list.prices.filter((p) => metadataOf(p).material === m.id)
      .sort((a, b) => String(metadataOf(a).scope).localeCompare(String(metadataOf(b).scope)));
    if (!own.length) return <p className="material-price"><span>Входит в цену изделия</span></p>;
    return own.map((p) => (
      <div className="material-price" key={p.id}>
        <span>{SCOPES[String(metadataOf(p).scope)] ?? "Наценка"}</span>
        {cell(p)}
      </div>
    ));
  };

  return (
    <Section title={text.title} hint={text.hint}>
      <div className="material-list">
        {materials.filter((m) => m.kind === kind).map((m) => {
          const off = m.is_active === false;
          const before = { name: m.name, look: m.look, hex: colorToHex(m.color) };
          return (
            <article className={off ? "material-tile is-off" : "material-tile"} key={m.id}>
              <div className={`material-look is-${m.look}`} style={{ backgroundColor: before.hex }} />
              <div className="material-info">
                <h4>{m.name}</h4>
                <p>{[LOOKS[kind][m.look], ralOf(before.hex)].filter(Boolean).join(", ")}</p>
                <span className={off ? "badge badge-default" : "badge badge-success"}>{off ? "Нет в продаже" : "В наличии"}</span>
              </div>
              <div className="material-prices">{pricesOf(m)}</div>
              <details>
                <summary>Изменить</summary>
                <form className="material-form" key={JSON.stringify(before)} onSubmit={(event) => change(event, m, before)}>
                  <label className="form-group">
                    <span className="form-label">Название</span>
                    <input className="form-input" name="name" defaultValue={m.name} maxLength={100} required />
                  </label>
                  <ColorField hex={before.hex} />
                  <LookField kind={kind} look={m.look} />
                  <button className="btn btn-primary btn-sm" disabled={busy}>Сохранить</button>
                  <button className="btn btn-secondary btn-sm" type="button" disabled={busy} onClick={() => save(m.id, async () => {
                    await apiPost(`/api/pricing/materials/${m.id}/active`, list.initData, { is_active: off });
                    return off ? "Снова в продаже." : "Снято с продажи. Бот это больше не предлагает.";
                  })}>
                    {off ? "Вернуть в продажу" : "Снять с продажи"}
                  </button>
                </form>
                {answerAt(m.id)}
              </details>
            </article>
          );
        })}
      </div>
      <details className="table-card pricing-add-card">
        <summary>{text.add}</summary>
        <form className="form-grid" key={added} onSubmit={add}>
          <label className="form-group">
            <span className="form-label">Название</span>
            <input className="form-input" name="name" maxLength={100} placeholder={text.example} required />
          </label>
          <ColorField />
          <LookField kind={kind} />
          {(kind === "glass" ? Object.keys(SCOPES) : ["percent"]).map((key) => (
            <label className="form-group" key={key}>
              <span className="form-label">{SCOPES[key] ? `${SCOPES[key]}, $/м²` : "Наценка, %"}</span>
              <input className="form-input" type="number" name={key} min="0" max={key === "percent" ? 100 : undefined} step="0.01"
                placeholder={key === "percent" ? "0" : "Пусто: цену назовёт мастер"} />
            </label>
          ))}
          <button className="btn btn-primary" disabled={busy}>{busy ? "Сохранение…" : "Добавить"}</button>
        </form>
        {answerAt("new")}
      </details>
    </Section>
  );
}
