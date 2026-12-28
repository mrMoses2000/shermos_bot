import { useCallback, useEffect, useRef, useState } from "react";
import { apiGet, type ApiAuth } from "./client";

const HANGS = 15000;
const STALE = 20000;

/**
 * What the server has at this address, asked for again and again while the page is in front, and at once when he comes back to it.
 * The server gives a mark with every answer. While nothing is new it answers only «the same», so asking often costs nothing.
 * ``changed`` grows after a decision on the page: then it is asked at once. No address: nothing is asked.
 */
export function useLive<T extends object>(path: string | null, initData: ApiAuth, pause: number, changed: unknown = 0) {
  const [data, setData] = useState<T | null>(null);
  const [failed, setFailed] = useState(false);
  const mark = useRef("");
  const asked = useRef(0);
  const good = useRef(0);

  const reload = useCallback(async () => {
    if (!path) return;
    const turn = ++asked.current;
    const address = mark.current ? `${path}${path.includes("?") ? "&" : "?"}seen=${mark.current}` : path;
    try {
      const answer = await apiGet<(T & { mark?: string }) | { same: true }>(address, initData);
      if (turn !== asked.current) return; // A later question is already on its way, or answered.
      good.current = Date.now();
      setFailed(false);
      if ("same" in answer) return;
      mark.current = answer.mark ?? "";
      setData(answer);
    } catch {
      // One lost answer among many is no trouble worth a word.
      if (turn === asked.current && Date.now() - good.current > STALE) setFailed(true);
    }
  }, [path, initData]);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let turn = 0;
    const ask = (first = false) => {
      clearTimeout(timer);
      const mine = ++turn;
      if (document.hidden && !first) return; // «back» goes on from here.
      // After a sleep of the phone a request may hang for minutes. The next one waits no longer than this.
      timer = setTimeout(() => ask(), pause + HANGS);
      void reload().then(() => {
        if (mine !== turn) return;
        clearTimeout(timer);
        timer = setTimeout(() => ask(), pause);
      });
    };
    const back = () => { if (!document.hidden) ask(); };
    ask(true);
    document.addEventListener("visibilitychange", back);
    window.addEventListener("online", back);
    return () => {
      turn = -1;
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", back);
      window.removeEventListener("online", back);
    };
  }, [reload, pause, changed]);

  return { data, failed, reload };
}
