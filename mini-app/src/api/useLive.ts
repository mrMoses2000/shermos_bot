import { useEffect, useRef, useState } from "react";
import { ApiError, apiGet, type ApiAuth } from "./client";

const PATIENCE = 60000; // A weak connection may need this long for a whole conversation.
const STALE = 20000;

/**
 * What the server has at this address, asked for again and again while the page is in front, and at once when he comes back to it.
 * The server gives a mark with every answer. While nothing is new it answers only «the same», so asking often costs nothing.
 * One question at a time: a new one ends the old one. ``changed`` grows after a decision on the page: then it is asked at once.
 * No address: nothing is asked. ``refused`` holds the words of the server when there is nothing to wait for.
 */
export function useLive<T extends object>(path: string | null, initData: ApiAuth, pause: number, changed: unknown = 0) {
  const [got, setGot] = useState<{ path: string; data: T } | null>(null);
  const [trouble, setTrouble] = useState<{ path: string; refused: string } | null>(null);
  const memory = useRef({ path: "", mark: "", good: 0 });

  useEffect(() => {
    if (!path) return;
    if (memory.current.path !== path) memory.current = { path, mark: "", good: 0 };
    const known = memory.current;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let running: AbortController | undefined;

    const later = () => {
      clearTimeout(timer);
      timer = setTimeout(() => { if (!document.hidden) ask(); }, pause); // Out of sight it rests, «back» goes on from here.
    };
    const lost = (err?: unknown) => {
      clearTimeout(timer);
      const refused = err instanceof ApiError && [403, 404].includes(err.status) ? err.detail || "Доступа нет." : "";
      // One lost answer among many is no trouble worth a word.
      if (refused || Date.now() - known.good > STALE) setTrouble({ path, refused });
      if (!refused) later();
    };
    function ask() {
      clearTimeout(timer);
      running?.abort();
      const mine = running = new AbortController();
      const enough = () => { mine.abort(); lost(); };
      // What he sees may be old by now: he is told so, and the answer is still welcome.
      timer = known.good ? setTimeout(() => {
        setTrouble({ path: path!, refused: "" });
        timer = setTimeout(enough, PATIENCE / 2);
      }, PATIENCE / 2) : setTimeout(enough, PATIENCE);
      const address = known.mark ? `${path}${path!.includes("?") ? "&" : "?"}seen=${known.mark}` : path!;
      apiGet<(T & { mark?: string }) | { same: true }>(address, initData, mine.signal).then((answer) => {
        if (mine.signal.aborted) return;
        known.good = Date.now();
        setTrouble(null);
        if (!("same" in answer)) {
          known.mark = answer.mark ?? "";
          setGot({ path: path!, data: answer });
        }
        later();
      }, (err) => { if (!mine.signal.aborted) lost(err); });
    }
    const back = () => {
      if (document.hidden) return;
      if (known.good) known.good = Date.now(); // The time out of sight does not count as silence of the server.
      ask();
    };
    ask();
    document.addEventListener("visibilitychange", back);
    window.addEventListener("online", back);
    return () => {
      clearTimeout(timer);
      running?.abort();
      document.removeEventListener("visibilitychange", back);
      window.removeEventListener("online", back);
    };
  }, [path, initData, pause, changed]);

  const mine = trouble?.path === path ? trouble : null;
  return { data: got?.path === path ? got.data : null, failed: Boolean(mine), refused: mine?.refused ?? "" };
}
