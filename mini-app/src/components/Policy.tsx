import { useEffect, useState } from "react";
import { apiGet, apiPatch, type ApiAuth } from "../api/client";

type Policy = { usd_kgs: number | null; followup_hours: number };

export default function PolicyField({ initData, field, onSaved }: {
  initData: ApiAuth; field: keyof Policy; onSaved?: (value: number | null) => void;
}) {
  const rate = field === "usd_kgs";
  const [draft, setDraft] = useState("");
  const [saved, setSaved] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const value = Number(draft.replace(",", "."));
  const valid = rate ? /^\d+([.,]\d{1,4})?$/.test(draft) && value > 0 && value <= 100000
    : /^\d+$/.test(draft) && value <= 720;

  function apply(data: Policy) {
    const next = String(data[field] ?? "");
    setSaved(next);
    setDraft(next);
  }

  useEffect(() => {
    let ignore = false;
    apiGet<Policy>("/api/pricing/policy", initData)
      .then(data => { if (!ignore) apply(data); })
      .catch(() => { if (!ignore) setMessage("Не удалось получить настройки. Обновите страницу."); });
    return () => { ignore = true; };
  }, [initData, field]);

  return <form className="policy-row" onSubmit={async event => {
    event.preventDefault();
    if (!valid || saved === undefined || busy) return;
    setBusy(true);
    setMessage("");
    try {
      const data = await apiPatch<Policy>("/api/pricing/policy", initData, { [field]: value });
      apply(data);
      onSaved?.(data[field]);
      setMessage("Изменение сохранено.");
    } catch { setMessage("Не удалось сохранить. Проверьте значение и повторите."); }
    finally { setBusy(false); }
  }}>
    <div>
      <label htmlFor={field}>{rate ? "Сколько сом в одном долларе" : "Часы ожидания ответа"}</label>
      <p className="section-subtitle">{rate
        ? "Цены вводите в долларах. Курс действует для новых расчётов."
        : "После паузы у клиента появится пометка «Пора написать»: внизу «Обзора» и в «Заказы», вкладка «Без замера». Введите 0, чтобы отключить, или от 1 до 720 часов."}</p>
      {saved === "" && rate && <p className="section-subtitle">Курс пока не задан.</p>}
      {message && <p role="status">{message}</p>}
    </div>
    <input id={field} className="form-input" inputMode={rate ? "decimal" : "numeric"} required
      disabled={busy || saved === undefined} value={draft}
      aria-invalid={draft !== saved && !valid} onChange={e => { setDraft(e.target.value); setMessage(""); }}/>
    <button className="btn btn-primary" disabled={saved === undefined || saved === draft || busy || !valid}>
      {busy ? "Сохранение…" : "Сохранить"}
    </button>
    {draft !== saved && saved !== undefined && !valid &&
      <p role="alert" className="section-subtitle">{rate ? "Введите курс больше 0 и до 100 000. Допустимо до 4 знаков после запятой." : "Укажите целое число от 0 до 720."}</p>}
  </form>;
}
