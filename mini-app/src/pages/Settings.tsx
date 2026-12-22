import type { ApiAuth } from "../api/client";
import PolicyField from "../components/Policy";

export default function Settings({ initData }: { initData: ApiAuth }) {
  return <div className="page-stack">
    <div className="section-heading">
      <h2 className="section-title">Настройки</h2>
      <p className="section-subtitle">Кабинет сотрудников · Бишкек (UTC+6)</p>
    </div>
    <PolicyField initData={initData} field="followup_hours"/>
    <a href="#pricing" className="btn btn-secondary">Перейти к ценам и курсу сома →</a>
  </div>;
}
