/**
 * A page that stays open on a phone can be older than the server. It then asks for data that have moved
 * and shows them as lost. The server names its build in every answer, and an older page reloads itself.
 */
const HEADER = "X-Cabinet-Build";
const RELOADED = "shermos.reloaded_for";
const JUST_OPENED_MS = 10_000;

let own = document.querySelector<HTMLScriptElement>('script[type="module"][src*="/assets/"]')?.src.split("/").pop() ?? "";
let server = "";
let openedAt = Date.now();
let touched = false;
let leaving = false;
let writes = 0;
const watchers = new Set<() => void>();

export const isOutdated = () => Boolean(own && server && server !== own);
export function watchBuild(changed: () => void) {
  watchers.add(changed);
  return () => { watchers.delete(changed); };
}

/** Something typed or chosen in this section may be unsaved, or a save is on its way: a reload would lose it. */
export const hasUnsaved = () => touched || writes > 0;

/** One reload for one build: if the old page comes back all the same, only the notice stays. */
function reload(): boolean {
  if (!isOutdated() || hasUnsaved()) return false;
  try {
    if (sessionStorage.getItem(RELOADED) === server) return false;
    sessionStorage.setItem(RELOADED, server);
  } catch {
    return false;
  }
  leaving = true;
  location.reload();
  return true;
}

/** True when the page is about to reload and the answer must not be shown. */
export function checkBuild(answer: Response, isWrite = false): boolean {
  const build = answer.headers.get(HEADER);
  if (build && build !== server) {
    server = build;
    watchers.forEach((changed) => changed());
  }
  // A section asks for several things at once. The later answers wait for the reload too.
  if (leaving) return !isWrite;
  // In the middle of reading the page does not jump: the notice offers the reload.
  return !isWrite && Date.now() - openedAt < JUST_OPENED_MS && reload();
}

/** A reload must not cut off an upload or a save. */
export async function whileWriting<T>(work: () => Promise<T>): Promise<T> {
  writes += 1;
  try {
    return await work();
  } finally {
    writes -= 1;
  }
}

const section = (url: string) => new URL(url).hash.split("/")[0];

export function startBuildWatch() {
  const touch = (event: Event) => {
    if (event.type !== "click" || (event.target as Element).closest?.("form")) touched = true;
  };
  for (const kind of ["input", "change", "click"]) document.addEventListener(kind, touch, true);
  window.addEventListener("hashchange", (event) => {
    // A conversation opens over a section, and the forms under it stay.
    if (section(event.newURL) === section(event.oldURL)) return;
    touched = false;
    openedAt = Date.now();
    reload();
  });
  // A phone keeps the page in memory for days and shows it again without a single request.
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible") return;
    openedAt = Date.now();
    void fetch("/health", { cache: "no-store" }).then((answer) => checkBuild(answer)).catch(() => {});
  });
}

/** Only for tests. */
export function resetBuild(build: string) {
  own = build;
  server = "";
  openedAt = Date.now();
  touched = false;
  leaving = false;
  writes = 0;
}
