import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const editorSpy = vi.hoisted(() => ({
  lastProps: null as null | {
    initData: unknown;
    initial: Record<string, unknown> | null;
    onClose: () => void;
    onSaved: () => void;
  },
}));

vi.mock("./galleryShared", () => ({
  PARTITION_LABELS: {
    sliding_2: "Раздвижная 2 створки",
    sliding_3: "Раздвижная 3 створки",
    sliding_4: "Раздвижная 4 створки",
    swing: "С распашной дверью",
    fixed: "Стационарная",
  },
  SHAPE_OPTIONS: ["Прямая", "Г-образная", "П-образная"],
  PrivatePhoto: ({ id, className, alt }: { id: string; className: string; alt?: string }) => (
    <img data-photo-id={id} className={className} alt={alt ?? "Пример работы"} src={`blob:${id}`} />
  ),
}));

vi.mock("./GalleryEditor", () => ({
  default: (props: {
    initData: unknown;
    initial: Record<string, unknown> | null;
    onClose: () => void;
    onSaved: () => void;
  }) => {
    editorSpy.lastProps = props;
    return (
      <div data-testid="gallery-editor">
        <span>{props.initial ? `Редактор: ${String(props.initial.id)}` : "Новая работа"}</span>
        <button type="button" onClick={props.onSaved}>
          Сохранить (мок)
        </button>
        <button type="button" onClick={props.onClose}>
          Закрыть (мок)
        </button>
      </div>
    );
  },
}));

import Gallery from "./Gallery";
import type { GalleryWork } from "./galleryShared";

let container: HTMLDivElement;
let root: Root;
const auth = { jwt: true } as const;

const flushAsync = () => new Promise<void>((resolve) => setTimeout(resolve, 0));

const sampleWorks: GalleryWork[] = [
  {
    id: "w-1",
    partition_type: "sliding_2",
    shape: "Прямая",
    glass_type: "Осветлённое",
    matting: "Сатин",
    title: "Чёрный профиль, проход 90 см",
    object_type: "Кухня-гостиная",
    notes: "Внутренняя заметка",
    is_published: true,
    photo_count: 3,
    cover_id: "p-101",
    created_at: "2026-12-01T10:00:00Z",
  },
  {
    id: "w-2",
    partition_type: "fixed",
    shape: "Г-образная",
    glass_type: "Бронза",
    matting: null,
    title: "Душевая перегородка в нише",
    object_type: "Спальня",
    notes: "",
    is_published: false,
    photo_count: 0,
    created_at: "2026-12-02T10:00:00Z",
  },
  {
    id: "w-3",
    partition_type: "sliding_3",
    shape: "П-образная",
    glass_type: "Прозрачное",
    matting: null,
    title: "Лофт-перегородка в кабинете",
    object_type: "Офис",
    notes: "",
    is_published: false,
    photo_count: 2,
    cover_id: "p-301",
    created_at: "2026-12-03T10:00:00Z",
  },
];

beforeEach(() => {
  editorSpy.lastProps = null;
  vi.stubGlobal("confirm", vi.fn(() => true));
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function buttonsByText(label: string) {
  return Array.from(container.querySelectorAll("button")).filter((el) =>
    el.textContent?.includes(label)
  );
}

function setInputValue(input: HTMLInputElement, value: string) {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

function setSelectValue(select: HTMLSelectElement, value: string) {
  Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")!.set!.call(select, value);
  select.dispatchEvent(new Event("change", { bubbles: true }));
}

function createWorksFetch(initial: GalleryWork[]) {
  let db = initial.map((w) => ({ ...w }));
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : (input as Request).url;
    const method = init?.method ?? "GET";

    if (url.endsWith("/api/gallery/works") && method === "GET") {
      return Response.json({ items: db });
    }
    const idMatch = url.match(/\/api\/gallery\/works\/([^/?]+)$/);
    if (idMatch && method === "GET") {
      const found = db.find((w) => w.id === idMatch[1]);
      if (!found) return Response.json({ detail: "Не найдено" }, { status: 404 });
      return Response.json({
        ...found,
        photos: found.cover_id
          ? [{ id: found.cover_id, work_id: found.id, file_path: "", sort_order: 0, width: null, height: null, size_bytes: null, url: "" }]
          : [],
      });
    }
    if (idMatch && method === "PATCH") {
      const body = JSON.parse(String(init?.body ?? "{}")) as Partial<GalleryWork>;
      db = db.map((w) => (w.id === idMatch[1] ? { ...w, ...body } : w));
      const updated = db.find((w) => w.id === idMatch[1]);
      return Response.json(updated);
    }
    if (idMatch && method === "DELETE") {
      db = db.filter((w) => w.id !== idMatch[1]);
      return Response.json({ ok: true });
    }
    return Response.json({ detail: "not stubbed" }, { status: 404 });
  });
  return fetchMock;
}

describe("Gallery library", () => {
  it("renders inviting architectural onboarding with no filters and one primary CTA when empty", async () => {
    vi.stubGlobal("fetch", createWorksFetch([]));

    await act(async () => {
      root.render(<Gallery initData={auth} />);
      await flushAsync();
    });

    expect(container.querySelector(".gl-onboarding")).not.toBeNull();
    expect(container.querySelector(".gl-blueprint")).not.toBeNull();
    expect(container.querySelector(".gl-toolbar")).toBeNull();
    expect(container.querySelectorAll("select")).toHaveLength(0);
    expect(container.querySelector('input[type="search"]')).toBeNull();

    const addButtons = buttonsByText("Добавить работу");
    expect(addButtons).toHaveLength(1);
    expect(addButtons[0].className).toContain("btn-primary");
  });

  it("renders error banner without onboarding when initial load fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Response.json({ detail: "Ошибка сервера" }, { status: 500 }))
    );

    await act(async () => {
      root.render(<Gallery initData={auth} />);
      await flushAsync();
    });

    expect(container.querySelector('[role="alert"]')?.textContent).toContain("Ошибка сервера");
    expect(container.querySelector(".gl-onboarding")).toBeNull();
    expect(buttonsByText("Повторить")).toHaveLength(1);
  });

  it("renders photo grid with covers, photo counts, statuses, and prevents publishing without photos", async () => {
    const fetchMock = createWorksFetch(sampleWorks);
    vi.stubGlobal("fetch", fetchMock);

    await act(async () => {
      root.render(<Gallery initData={auth} />);
      await flushAsync();
    });

    const cards = Array.from(container.querySelectorAll(".gl-card"));
    expect(cards).toHaveLength(3);

    expect(container.textContent).toContain("3 работы · 1 опубликовано · 2 черновика");
    expect(cards[0].querySelector('img[data-photo-id="p-101"]')).not.toBeNull();
    expect(cards[0].textContent).toContain("3 фото");
    expect(cards[0].textContent).toContain("Опубликовано");
    expect(cards[0].textContent).toContain("Кухня-гостиная");
    expect(cards[0].textContent).toContain("Осветлённое · Сатин");

    // Draft with 0 photos must not allow publishing.
    const publishBtn = Array.from(cards[1].querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Опубликовать")
    )!;
    expect(publishBtn.disabled).toBe(true);
    expect(cards[1].textContent).toContain("0 фото");

    // Toggling a published work hides it via PATCH.
    const hideBtn = Array.from(cards[0].querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Скрыть")
    )!;
    await act(async () => {
      hideBtn.click();
      await flushAsync();
    });
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/gallery/works/w-1",
      expect.objectContaining({
        method: "PATCH",
        body: JSON.stringify({ is_published: false }),
      })
    );
  });

  it("filters by search, publication, type, shape and resets all filters", async () => {
    vi.stubGlobal("fetch", createWorksFetch(sampleWorks));

    await act(async () => {
      root.render(<Gallery initData={auth} />);
      await flushAsync();
    });

    const search = container.querySelector<HTMLInputElement>('input[type="search"]')!;
    act(() => setInputValue(search, "офис"));
    expect(container.querySelectorAll(".gl-card")).toHaveLength(1);
    expect(container.textContent).toContain("Лофт-перегородка в кабинете");

    // Escape clears search.
    act(() => {
      search.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    expect(search.value).toBe("");
    expect(container.querySelectorAll(".gl-card")).toHaveLength(3);

    // Segmented publication filter.
    act(() => buttonsByText("Опубликовано")[0].click());
    expect(container.querySelectorAll(".gl-card")).toHaveLength(1);
    expect(container.textContent).toContain("Чёрный профиль");

    // Combine with incompatible shape -> filtered empty state with reset.
    const shapeSelect = container.querySelector<HTMLSelectElement>(
      'select[aria-label="Фильтр по форме"]'
    )!;
    act(() => setSelectValue(shapeSelect, "П-образная"));
    expect(container.querySelectorAll(".gl-card")).toHaveLength(0);
    expect(container.querySelector(".gl-onboarding")).toBeNull();
    expect(container.textContent).toContain("Работы не найдены");

    act(() => buttonsByText("Сбросить фильтры")[0].click());
    expect(container.querySelectorAll(".gl-card")).toHaveLength(3);

    // Type filter.
    const typeSelect = container.querySelector<HTMLSelectElement>(
      'select[aria-label="Фильтр по конструкции"]'
    )!;
    act(() => setSelectValue(typeSelect, "fixed"));
    expect(container.querySelectorAll(".gl-card")).toHaveLength(1);
    expect(container.textContent).toContain("Душевая перегородка в нише");
  });

  it("opens GalleryEditor for create (null) and edit (via GET details), then reloads on save", async () => {
    const fetchMock = createWorksFetch(sampleWorks);
    vi.stubGlobal("fetch", fetchMock);

    await act(async () => {
      root.render(<Gallery initData={auth} />);
      await flushAsync();
    });

    // Create mode passes initial: null.
    act(() => buttonsByText("Добавить работу")[0].click());
    expect(container.querySelector('[data-testid="gallery-editor"]')?.textContent).toContain(
      "Новая работа"
    );
    expect(editorSpy.lastProps?.initial).toBeNull();

    // Close returns to list.
    act(() => buttonsByText("Закрыть (мок)")[0].click());
    expect(container.querySelectorAll(".gl-card")).toHaveLength(3);

    // Edit mode fetches details including photos first.
    await act(async () => {
      buttonsByText("Изменить")[0].click();
      await flushAsync();
    });
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/gallery/works/w-1",
      expect.anything()
    );
    expect(editorSpy.lastProps?.initial?.id).toBe("w-1");
    expect(Array.isArray(editorSpy.lastProps?.initial?.photos)).toBe(true);

    const getsBeforeSave = fetchMock.mock.calls.filter(
      ([url, init]) => String(url).endsWith("/api/gallery/works") && (!init?.method || init.method === "GET")
    ).length;

    await act(async () => {
      buttonsByText("Сохранить (мок)")[0].click();
      await flushAsync();
    });

    const getsAfterSave = fetchMock.mock.calls.filter(
      ([url, init]) => String(url).endsWith("/api/gallery/works") && (!init?.method || init.method === "GET")
    ).length;
    expect(getsAfterSave).toBe(getsBeforeSave + 1);
  });

  it("confirms deletion and skips DELETE when cancelled", async () => {
    const fetchMock = createWorksFetch(sampleWorks);
    vi.stubGlobal("fetch", fetchMock);
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);

    await act(async () => {
      root.render(<Gallery initData={auth} />);
      await flushAsync();
    });

    await act(async () => {
      buttonsByText("Удалить")[0].click();
      await flushAsync();
    });
    expect(confirmSpy).toHaveBeenCalledTimes(1);
    expect(container.querySelectorAll(".gl-card")).toHaveLength(3);
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "DELETE")).toBe(false);

    await act(async () => {
      buttonsByText("Удалить")[0].click();
      await flushAsync();
    });
    expect(confirmSpy).toHaveBeenCalledTimes(2);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/gallery/works/w-1",
      expect.objectContaining({ method: "DELETE" })
    );
    expect(container.querySelectorAll(".gl-card")).toHaveLength(2);
  });
});
