import { useSyncExternalStore } from "react";
import { hasUnsaved, isOutdated, watchBuild } from "../version";

/** Seen only when the page is older than the server and could not reload by itself. */
export default function UpdateNotice() {
  if (!useSyncExternalStore(watchBuild, isOutdated)) return null;
  const refresh = () => {
    if (!hasUnsaved() || window.confirm("Если вы что-то ввели и не сохранили, оно пропадёт. Обновить страницу?")) location.reload();
  };
  return (
    <div className="notice update-notice" role="status">
      <p>Кабинет обновился. На старой странице видны не все данные.</p>
      <button type="button" onClick={refresh}>Обновить</button>
    </div>
  );
}
