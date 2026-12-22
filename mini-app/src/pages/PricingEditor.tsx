import { useEffect, useState } from "react";
import { apiGet, apiPost, type ApiAuth } from "../api/client";
import PriceTable, { type Material, type Price } from "../components/PriceTable";
import PolicyField from "../components/Policy";
import Spinner from "../components/Spinner";

export default function PricingEditor({ initData }: { initData: ApiAuth }) {
  const [issue, setIssue] = useState("");
  const [prices, setPrices] = useState<Price[] | null>(null);
  const [materials, setMaterials] = useState<Material[] | null>(null);

  useEffect(() => {
    Promise.all([
      apiGet<{ items: Price[] }>("/api/pricing/prices", initData),
      apiGet<{ items: Material[] }>("/api/pricing/materials", initData)
    ])
      .then(([pricesData, materialsData]) => {
        setPrices(pricesData.items);
        setMaterials(materialsData.items);
      })
      .catch(() => {
        setPrices([]);
        setMaterials([]);
      });
  }, [initData]);

  if (!prices || !materials) return <Spinner />;
  if (prices.length === 0) {
    return (
      <div className="empty-state">
        <div className="empty-state-icon" aria-hidden="true">
          💳
        </div>
        <p className="empty-state-text">Прайс-лист пока не загружен.</p>
      </div>
    );
  }
  return (
    <div className="page-stack">
      <div className="section-heading">
        <h2 className="section-title">Цены</h2>
        <p className="section-subtitle">Нажмите на сумму. Введите новое значение и сохраните его.</p>
      </div>
      <PolicyField initData={initData} field="usd_kgs"/>
      <details className="table-card" style={{padding:16}}>
        <summary>Добавить услугу в прайс</summary>
        <p className="section-subtitle">Дополнительные услуги согласуются отдельно. В автоматический расчёт они не входят.</p>
        <form className="form-grid" onSubmit={async e => {
          e.preventDefault();
          const form = e.currentTarget;
          const fields = new FormData(form);
          try {
            const item = await apiPost<Price>("/api/pricing/prices", initData, {
              name: fields.get("name"), amount: Number(fields.get("amount")), unit: fields.get("unit")
            });
            setPrices(prev => [...(prev || []), item]);
            setIssue("Услуга добавлена");
            form.reset();
          } catch { setIssue("Не удалось добавить услугу"); }
        }}>
          <input className="form-input" name="name" placeholder="Название услуги" maxLength={100} required />
          <input className="form-input" type="number" name="amount" min="0" step="0.01" placeholder="Цена в USD" required />
          <select className="form-select" name="unit"><option value="piece">За штуку</option><option value="sqm">За м²</option></select>
          <button className="btn btn-primary">Добавить</button>
        </form>
        <p role="status">{issue}</p>
      </details>
      <PriceTable
        initData={initData}
        materials={materials}
        prices={prices}
        onMaterialSaved={(saved) =>
          setMaterials((current) =>
            (current || []).map((material) => (material.id === saved.id ? saved : material))
          )
        }
        onPriceSaved={(saved) =>
          setPrices((current) => (current || []).map((price) => (price.id === saved.id ? saved : price)))
        }
      />
    </div>
  );
}
