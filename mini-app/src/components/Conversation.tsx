import { useEffect, useLayoutEffect, useRef, useState, type SyntheticEvent } from "react";
import { apiBlob, type ApiAuth } from "../api/client";
import { useLive } from "../api/useLive";
import { clock, dateKey, dayLabel, digits, plural } from "../format";
import Spinner from "./Spinner";
import "./Conversation.css";

export type Person = {
  chat_id: number;
  name: string;
  phone: string;
  address: string;
  colleague: boolean;
  last_at: string;
  waits: boolean;
  last_words: string;
  stage: "visit" | "order" | "open";
  stage_words: string;
  order: string;
};

type Message = {
  id: string;
  at: string;
  side: "client" | "company";
  text: string;
  quote: string;
  note: string;
  voice: boolean;
  picture: boolean;
  images: string[];
  audio: string | null;
};

type Talk = { person: Person; messages: Message[]; timezone: string };

const REFRESH = 4000; // As in a messenger: he sees new words almost at once.

/** The file as an address for <img> and <audio>. It is given only to signed-in staff, so a plain address would not work. */
function useFile(path: string | null, initData: ApiAuth) {
  const [file, setFile] = useState({ url: "", failed: false });
  useEffect(() => {
    setFile({ url: "", failed: false });
    if (!path) return;
    let url = "";
    let gone = false;
    apiBlob(path, initData)
      .then((blob) => {
        if (gone) return;
        url = URL.createObjectURL(blob);
        setFile({ url, failed: false });
      })
      .catch(() => { if (!gone) setFile({ url: "", failed: true }); });
    return () => {
      gone = true;
      if (url) URL.revokeObjectURL(url);
    };
  }, [path, initData]);
  return file;
}

function Picture({ path, initData, onOpen }: { path: string; initData: ApiAuth; onOpen: () => void }) {
  const box = useRef<HTMLButtonElement>(null);
  const [near, setNear] = useState(typeof IntersectionObserver === "undefined");
  const { url, failed } = useFile(near ? `${path}?w=320` : null, initData);

  // A long conversation has dozens of pictures. Only those that come into view are loaded.
  useEffect(() => {
    if (near || !box.current) return;
    const watch = new IntersectionObserver((seen) => { if (seen.some((one) => one.isIntersecting)) setNear(true); }, { rootMargin: "400px" });
    watch.observe(box.current);
    return () => watch.disconnect();
  }, [near]);

  if (failed) return <p className="chat-note">Картинка не загрузилась. Закройте переписку и откройте снова.</p>;
  return (
    <button type="button" ref={box} className="chat-picture" aria-label="Увеличить картинку" onClick={onOpen}>
      {url && <img src={url} alt="" />}
    </button>
  );
}

function Voice({ path, initData }: { path: string; initData: ApiAuth }) {
  const [wanted, setWanted] = useState(false);
  const [mute, setMute] = useState(false);
  const { url, failed } = useFile(wanted ? path : null, initData);
  if (failed) return <p className="chat-note">Запись не загрузилась.</p>;
  if (mute) return <p className="chat-note">Этот браузер не проигрывает такие записи. Слова записаны выше.</p>;
  if (url) return <audio src={url} controls autoPlay onError={() => setMute(true)} />;
  return <button type="button" className="chat-listen" disabled={wanted} onClick={() => setWanted(true)}>{wanted ? "Загружаю" : "Послушать"}</button>;
}

function Bubble({ message, name, base, zone, initData, onPicture }: {
  message: Message; name: string; base: string; zone: string; initData: ApiAuth; onPicture: (path: string) => void;
}) {
  const client = message.side === "client";
  return (
    <li className={client ? "chat-bubble" : "chat-bubble is-ours"}>
      <p className="chat-who">{client ? name : "Бот"}, <time dateTime={message.at}>{clock(message.at, zone)}</time></p>
      {message.quote && <p className="chat-quote">{message.quote}</p>}
      {message.voice && <p className="chat-note">{message.text ? "Голосовое, записано словами" : "Голосовое сообщение"}</p>}
      {message.text && <p className="chat-text">{message.text}</p>}
      {message.audio && <Voice path={`${base}/media/${message.audio}`} initData={initData} />}
      {message.images.map((image) => (
        <Picture key={image} path={`${base}/media/${image}`} initData={initData} onOpen={() => onPicture(`${base}/media/${image}`)} />
      ))}
      {message.picture && message.images.length === 0 && <p className="chat-note">Картинка. Файл не сохранился.</p>}
      {message.note && <p className="chat-note">{message.picture ? `Бот увидел: ${message.note}` : message.note}</p>}
    </li>
  );
}

function Enlarged({ path, initData, onClose }: { path: string; initData: ApiAuth; onClose: () => void }) {
  const { url, failed } = useFile(`${path}?w=960`, initData);
  return (
    <button type="button" className="chat-enlarged" onClick={onClose} aria-label="Закрыть картинку" autoFocus>
      {failed ? <span>Картинка не загрузилась</span> : url ? <img src={url} alt="" /> : <span>Загружаю</span>}
    </button>
  );
}

/** The whole conversation of the bot with one client. ``base`` is its address on the server: of the client or of the visit. */
export default function Conversation({ base, initData, onClose }: { base: string; initData: ApiAuth; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const atEnd = useRef(true);
  const outside = useRef(false);
  const { data: talk, failed, refused } = useLive<Talk>(base, initData, REFRESH);
  const [read, setRead] = useState(0); // The time of the newest message he has seen.
  const [big, setBig] = useState("");
  const [file, setFile] = useState<"" | "making" | "failed">("");

  // Closed while it is still on the page: then the browser returns the focus to the line or button that opened it.
  useLayoutEffect(() => {
    const element = dialog.current;
    if (element && !element.open) element.showModal();
    return () => element?.close();
  }, []);
  // The newest words are what people look for. New ones do not pull him away from what he is reading above, a button tells of them.
  // Counted by time: when the bot answers, messages in a row become one, and the list may even get shorter.
  const toEnd = () => { if (list.current) list.current.scrollTop = list.current.scrollHeight; };
  const newest = Date.parse(talk?.messages[talk.messages.length - 1]?.at ?? "") || 0;
  const unread = read ? talk?.messages.filter((message) => Date.parse(message.at) > read).length ?? 0 : 0;
  useLayoutEffect(() => {
    if (!talk || !atEnd.current) return;
    toEnd();
    setRead(newest);
  }, [talk, newest]);

  function cancel(event: SyntheticEvent) {
    event.preventDefault();
    if (big) setBig("");
    else onClose();
  }

  async function download() {
    setFile("making");
    try {
      const url = URL.createObjectURL(await apiBlob(`${base}/file`, initData));
      const link = document.createElement("a");
      link.href = url;
      link.download = `Переписка, ${talk?.person.name || talk?.person.phone}.pdf`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
      setFile("");
    } catch {
      setFile("failed");
    }
  }

  const person = talk?.person;
  const zone = talk?.timezone;
  const phone = digits(person?.phone);
  const days = new Map<string, Array<[string, Message]>>();
  const keys = new Set<string>();
  for (const message of talk?.messages ?? []) {
    // The number of a message changes when the bot has answered it. Its file keeps the name, so a voice plays on.
    const file = message.audio ?? message.images[0];
    const key = file && !keys.has(file) ? file : message.id;
    keys.add(key);
    const day = dateKey(message.at, zone);
    days.set(day, [...(days.get(day) ?? []), [key, message]]);
  }

  return (
    <dialog ref={dialog} className="chat" aria-label={person ? `Переписка: ${person.name || person.phone}` : "Переписка"} onCancel={cancel}
      onKeyDown={(event) => { if (event.key === "Escape" && big) cancel(event); }}
      onClose={() => { if (!dialog.current?.open) onClose(); }}
      // Text may be selected with a mouse that is released outside. Only a press that began outside closes the window.
      onPointerDown={(event) => { outside.current = event.target === dialog.current; }}
      onClick={(event) => { if (event.target === dialog.current && outside.current) onClose(); }}>
      <div className="chat-body">
        <header className="chat-head">
          <div>
            <h2>{person ? person.name || person.phone : "Переписка"}</h2>
            {person && <p>{[person.name && person.phone, person.stage_words].filter(Boolean).join(", ")}</p>}
            {person?.order && <p>{person.order}</p>}
          </div>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Закрыть</button>
        </header>
        {person && (
          <div className="links chat-links">
            <a href={"tel:+" + phone}>Позвонить</a>
            <a href={"https://wa.me/" + phone} target="_blank" rel="noreferrer">WhatsApp</a>
            <button type="button" disabled={file === "making"} onClick={() => void download()}>{file === "making" ? "Готовлю файл" : "Скачать PDF"}</button>
            {file === "failed" && <span role="alert">Файл не получился. Попробуйте ещё раз.</span>}
          </div>
        )}
        {failed && <p role="alert" className="error-banner chat-failed">{refused || (talk ? "Новые сообщения не загружаются. Проверьте интернет." : "Не удалось загрузить переписку. Проверьте интернет, она откроется сама.")}</p>}
        <div className="chat-list" ref={list} tabIndex={0} aria-label="Сообщения"
          onScroll={({ currentTarget: at }) => {
            atEnd.current = at.scrollHeight - at.scrollTop - at.clientHeight < 80;
            if (atEnd.current) setRead(newest);
          }}>
          {!talk && !failed && <Spinner />}
          {talk?.messages.length === 0 && <div className="empty-state"><p>Сообщений пока нет.</p></div>}
          {[...days].map(([day, messages]) => (
            <section key={day}>
              <h3>{dayLabel(messages[0][1].at, zone)}</h3>
              <ol>
                {messages.map(([key, message]) => (
                  <Bubble key={key} message={message} name={person?.name || "Клиент"} base={base} zone={zone!} initData={initData} onPicture={setBig} />
                ))}
              </ol>
            </section>
          ))}
        </div>
        <div className="chat-news" role="status">
          {unread > 0 && <button type="button" className="btn btn-primary" onClick={toEnd}>{unread} {plural(unread, "новое сообщение", "новых сообщения", "новых сообщений")}</button>}
        </div>
      </div>
      {big && <Enlarged path={big} initData={initData} onClose={() => setBig("")} />}
    </dialog>
  );
}
