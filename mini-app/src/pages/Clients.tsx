import { useEffect, useState } from "react";
import { apiGet, type ApiAuth } from "../api/client";
import Spinner from "../components/Spinner";
import { digits } from "../format";

export type Client = {
  chat_id: number;
  first_name?: string | null;
  username?: string | null;
  name?: string | null;
  phone?: string | null;
  address?: string | null;
};

export default function Clients({ initData }: { initData: ApiAuth }) {
  const [clients, setClients] = useState<Client[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [query, setQuery] = useState("");

  useEffect(() => {
    apiGet<{ items?: Client[] }>("/api/clients?limit=200", initData)
      .then((data) => setClients(data.items ?? []))
      .catch(() => { setFailed(true); setClients([]); });
  }, [initData]);

  if (!clients) return <Spinner />;
  const words = query.toLowerCase().trim();
  const visible = clients.filter((client) =>
    !words || [client.name, client.first_name, client.phone, client.address].some((value) => value?.toLowerCase().includes(words))
    || (digits(words).length > 2 && digits(client.phone).includes(digits(words))));

  return (
    <div className="page-stack">
      <div className="section-heading">
        <h1 className="section-title">Клиенты</h1>
        <p className="section-subtitle">Все, кто писал боту в WhatsApp.</p>
      </div>
      {failed && <p role="alert" className="error-banner">Не удалось загрузить клиентов. Проверьте интернет и обновите страницу.</p>}
      {clients.length > 0 && (
        <input className="form-input" type="search" aria-label="Поиск клиента" placeholder="Имя, телефон или адрес"
          value={query} onChange={(event) => setQuery(event.target.value)} />
      )}
      {visible.length > 0 && (
        <div className="sheet">
          {visible.map((client) => {
            const phone = digits(client.phone);
            return (
              <article className="row" key={client.chat_id}>
                <div className="row-main">
                  <h2>{client.name || client.first_name || "Имя не указано"}</h2>
                  <p>{[client.phone, client.address].filter(Boolean).join(" · ") || "Телефон и адрес не указаны"}</p>
                </div>
                {phone && (
                  <div className="links">
                    <a href={"tel:+" + phone}>Позвонить</a>
                    <a href={"https://wa.me/" + phone} target="_blank" rel="noreferrer">WhatsApp</a>
                  </div>
                )}
              </article>
            );
          })}
        </div>
      )}
      {!failed && visible.length === 0 && (
        <div className="empty-state"><p>{clients.length ? "Никого не нашли. Проверьте имя или номер." : "Клиентов пока нет. Первый появится после сообщения боту."}</p></div>
      )}
    </div>
  );
}
