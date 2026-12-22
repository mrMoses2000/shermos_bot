import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import GalleryEditor from "./GalleryEditor";
import type { GalleryPhoto, GalleryWork } from "./galleryShared";

vi.mock("./galleryShared", () => {
  return {
    PARTITION_LABELS: {
      sliding_2: "Раздвижная 2 створки",
      sliding_3: "Раздвижная 3 створки",
      sliding_4: "Раздвижная 4 створки",
      swing: "С распашной дверью",
      fixed: "Стационарная",
    },
    SHAPE_OPTIONS: ["Прямая", "Г-образная", "П-образная", "Пятиугольная"],
    PLACES: [["bathroom", "Ванная"], ["room", "Комната"], ["office", "Офис"]],
    PrivatePhoto: ({ id, className, alt }: { id: string; className: string; alt?: string }) => (
      <img className={className} src={`/mock/${id}`} alt={alt ?? "Пример работы"} data-photo-id={id} />
    ),
  };
});

let container: HTMLDivElement;
let root: Root;
const auth = { jwt: true } as const;

const flushAsync = () => new Promise<void>((resolve) => setTimeout(resolve, 0));

function makeFile(name: string, type = "image/jpeg", sizeBytes = 1024): File {
  return new File([new Uint8Array(sizeBytes)], name, { type });
}

function makePhoto(id: string, workId = "w-1", sortOrder = 0): GalleryPhoto {
  return {
    id,
    work_id: workId,
    file_path: `${id}.jpg`,
    sort_order: sortOrder,
    width: 1200,
    height: 900,
    size_bytes: 204800,
    url: `/api/gallery/photos/${id}`,
  };
}

function setInputValue(input: HTMLInputElement | HTMLTextAreaElement, value: string) {
  const proto = input instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto, "value")!.set!.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

function selectFiles(files: File[]) {
  const input = container.querySelector<HTMLInputElement>('input[type="file"]')!;
  Object.defineProperty(input, "files", { value: files, configurable: true });
  input.dispatchEvent(new Event("change", { bubbles: true }));
}

function buttonByText(label: string): HTMLButtonElement | undefined {
  return Array.from(container.querySelectorAll("button")).find((el) =>
    el.textContent?.trim().includes(label),
  );
}

let origCreateObjectURL: PropertyDescriptor | undefined;
let origRevokeObjectURL: PropertyDescriptor | undefined;

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  origCreateObjectURL = Object.getOwnPropertyDescriptor(URL, "createObjectURL");
  origRevokeObjectURL = Object.getOwnPropertyDescriptor(URL, "revokeObjectURL");
  Object.defineProperty(URL, "createObjectURL", {
    configurable: true,
    writable: true,
    value: vi.fn((file: File) => `blob:${file.name}`),
  });
  Object.defineProperty(URL, "revokeObjectURL", {
    configurable: true,
    writable: true,
    value: vi.fn(),
  });
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  if (origCreateObjectURL) Object.defineProperty(URL, "createObjectURL", origCreateObjectURL);
  if (origRevokeObjectURL) Object.defineProperty(URL, "revokeObjectURL", origRevokeObjectURL);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("GalleryEditor", () => {
  it("loads glass suggestions, accepts null shape, saves new work as draft without publishing", async () => {
    const calls: Array<{ url: string; method: string; body?: unknown }> = [];
    const onSaved = vi.fn();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const method = init?.method ?? "GET";
        if (url === "/api/pricing/materials?kind=glass") {
          return Response.json({ items: [{ name: "Осветлённое 10 мм" }] });
        }
        if (url === "/api/gallery/works" && method === "POST") {
          calls.push({ url, method, body: JSON.parse(String(init?.body)) });
          return Response.json({ id: "w-new", is_published: false, photos: [] });
        }
        if (url === "/api/gallery/works/w-new/photos" && method === "POST") {
          const fd = init?.body as FormData;
          const file = fd.getAll("files")[0] as File;
          calls.push({ url, method, body: file.name });
          return Response.json({ items: [makePhoto(`p-${file.name}`, "w-new")] });
        }
        throw new Error(`Unexpected call: ${method} ${url}`);
      }),
    );

    await act(async () => {
      root.render(<GalleryEditor initData={auth} initial={null} onClose={vi.fn()} onSaved={onSaved} />);
      await flushAsync();
    });

    expect(container.querySelector('datalist option[value="Осветлённое 10 мм"]')?.getAttribute("value")).toBe("Осветлённое 10 мм");

    act(() => {
      setInputValue(container.querySelector<HTMLInputElement>('input[placeholder*="Чёрный профиль"]')!, "Тонкий чёрный профиль");
      selectFiles([makeFile("a.jpg")]);
    });

    await act(async () => {
      buttonByText("Сохранить черновик")!.click();
      await flushAsync();
    });

    expect(calls).toEqual([
      {
        url: "/api/gallery/works",
        method: "POST",
        body: expect.objectContaining({
          partition_type: "sliding_2",
          shape: null,
          title: "Тонкий чёрный профиль",
          is_published: false,
        }),
      },
      {
        url: "/api/gallery/works/w-new/photos",
        method: "POST",
        body: "a.jpg",
      },
    ]);
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  it("creates as draft, uploads files, sets chosen local main photo cover, and patches publish last", async () => {
    const sequence: string[] = [];
    const onSaved = vi.fn();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const method = init?.method ?? "GET";
        if (url === "/api/pricing/materials?kind=glass") {
          return Response.json({ items: [] });
        }
        if (url === "/api/gallery/works" && method === "POST") {
          const payload = JSON.parse(String(init?.body));
          expect(payload.is_published).toBe(false);
          sequence.push("create-draft");
          return Response.json({ id: "w-10", is_published: false, photos: [] });
        }
        if (url === "/api/gallery/works/w-10/photos" && method === "POST") {
          const file = (init?.body as FormData).getAll("files")[0] as File;
          sequence.push(`upload:${file.name}`);
          return Response.json({ items: [makePhoto(file.name === "second.webp" ? "p-2" : "p-1", "w-10")] });
        }
        if (url === "/api/gallery/works/w-10/cover" && method === "POST") {
          expect(JSON.parse(String(init?.body))).toEqual({ photo_id: "p-2" });
          sequence.push("cover:p-2");
          return Response.json({ ok: true });
        }
        if (url === "/api/gallery/works/w-10" && method === "PATCH") {
          const payload = JSON.parse(String(init?.body));
          expect(payload).toEqual({ is_published: true });
          sequence.push("publish");
          return Response.json({ id: "w-10", is_published: true });
        }
        throw new Error(`Unexpected call: ${method} ${url}`);
      }),
    );

    await act(async () => {
      root.render(<GalleryEditor initData={auth} initial={null} onClose={vi.fn()} onSaved={onSaved} />);
      await flushAsync();
    });

    act(() => {
      setInputValue(container.querySelector<HTMLInputElement>('input[placeholder*="Чёрный профиль"]')!, "Светлая перегородка");
      selectFiles([makeFile("first.jpg", "image/jpeg"), makeFile("second.webp", "image/webp")]);
    });

    // Pick second local photo as main
    const makeMainBtns = Array.from(container.querySelectorAll("button")).filter((el) =>
      el.textContent?.includes("Сделать главным"),
    );
    expect(makeMainBtns).toHaveLength(1); // first is already main
    act(() => {
      makeMainBtns[0].click();
    });

    await act(async () => {
      buttonByText("Опубликовать")!.click();
      await flushAsync();
    });

    expect(sequence).toEqual(["create-draft", "upload:first.jpg", "upload:second.webp", "cover:p-2", "publish"]);
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  it("retains work id and successful photos on partial failure, disables controls in flight, retries only failed files without auto-publishing", async () => {
    let failSecond = true;
    let resolveInFlight: ((val: Response) => void) | null = null;
    const calls: string[] = [];
    const onSaved = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const method = init?.method ?? "GET";
        if (url === "/api/pricing/materials?kind=glass") {
          return Response.json({ items: [] });
        }
        if (url === "/api/gallery/works" && method === "POST") {
          expect(JSON.parse(String(init?.body)).is_published).toBe(false);
          calls.push("POST:/works");
          return Response.json({ id: "w-42", is_published: false, photos: [] });
        }
        if (url === "/api/gallery/works/w-42/photos" && method === "POST") {
          const file = (init?.body as FormData).getAll("files")[0] as File;
          calls.push(`UPLOAD:${file.name}`);
          if (file.name === "two.png" && failSecond) {
            return new Promise<Response>((resolve) => {
              resolveInFlight = resolve;
            });
          }
          return Response.json({ items: [makePhoto(`id-${file.name}`, "w-42")] });
        }
        if (url === "/api/gallery/works/w-42" && method === "PATCH") {
          const body = JSON.parse(String(init?.body));
          calls.push(`PATCH:${JSON.stringify(body)}`);
          return Response.json({ id: "w-42", ...body });
        }
        throw new Error(`Unexpected call: ${method} ${url}`);
      }),
    );

    await act(async () => {
      root.render(<GalleryEditor initData={auth} initial={null} onClose={vi.fn()} onSaved={onSaved} />);
      await flushAsync();
    });

    act(() => {
      setInputValue(container.querySelector<HTMLInputElement>('input[placeholder*="Чёрный профиль"]')!, "Лофт перегородка");
      selectFiles([
        makeFile("one.jpg", "image/jpeg"),
        makeFile("two.png", "image/png"),
        makeFile("three.webp", "image/webp"),
      ]);
    });

    // Click publish — pauses mid-flight on two.png
    await act(async () => {
      buttonByText("Опубликовать")!.click();
      await flushAsync();
    });

    // Controls disabled while upload is in flight
    expect(buttonByText("Публикация…")?.disabled).toBe(true);
    expect(buttonByText("Сохранить черновик")?.disabled).toBe(true);
    expect(container.querySelector<HTMLInputElement>('input[type="text"]')?.disabled).toBe(true);

    // Fail two.png
    await act(async () => {
      resolveInFlight!(Response.json({ detail: "Сбой сервера при загрузке" }, { status: 500 }));
      await flushAsync();
    });

    expect(calls).toEqual(["POST:/works", "UPLOAD:one.jpg", "UPLOAD:two.png", "UPLOAD:three.webp"]);
    expect(onSaved).not.toHaveBeenCalled();
    expect(container.querySelector('[role="alert"]')?.textContent).toContain("Публикация отложена");
    expect(container.querySelectorAll('img[data-photo-id]')).toHaveLength(3); // 2 saved + 1 preview (one.jpg)
    expect(container.textContent).toContain("Повторить загрузку (1)");
    expect(container.textContent).toContain("Черновик");

    // Retry ONLY failed file — must NOT create a duplicate work or auto-publish
    failSecond = false;
    calls.length = 0;
    await act(async () => {
      buttonByText("Повторить загрузку (1)")!.click();
      await flushAsync();
    });

    expect(calls).toEqual(["UPLOAD:two.png"]);
    expect(onSaved).not.toHaveBeenCalled();
    expect(container.textContent).toContain("Черновик");
    expect(container.querySelector('[role="status"]')?.textContent).toContain("Все фото загружены");

    // Explicit publish after retry
    calls.length = 0;
    await act(async () => {
      buttonByText("Опубликовать")!.click();
      await flushAsync();
    });

    expect(calls).toHaveLength(2);
    expect(calls[0]).toMatch(/^PATCH:\{"partition_type":/);
    expect(calls[1]).toBe('PATCH:{"is_published":true}');
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  it("rejects files over 8 MiB and unsupported formats while keeping valid files", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Response.json({ items: [] })),
    );

    await act(async () => {
      root.render(<GalleryEditor initData={auth} initial={null} onClose={vi.fn()} onSaved={vi.fn()} />);
      await flushAsync();
    });

    act(() => {
      selectFiles([
        makeFile("anim.gif", "image/gif", 1024),
        makeFile("huge.jpg", "image/jpeg", 8 * 1024 * 1024 + 1),
        makeFile("ok.png", "image/png", 8 * 1024 * 1024),
      ]);
    });

    const alert = container.querySelector('[role="alert"]')?.textContent ?? "";
    expect(alert).toContain("anim.gif");
    expect(alert).toContain("huge.jpg");
    expect(container.textContent).toContain("ok.png");
    expect(container.textContent).toContain("1 фото");
  });

  it("edits a published work without silently changing publish status, updates cover, and allows explicit unpublish", async () => {
    const existing: GalleryWork = {
      id: "w-pub",
      partition_type: "sliding_3",
      shape: "Г-образная",
      glass_type: "Бронза",
      matting: "Сатин",
      title: "Старое описание",
      object_type: "Спальня",
      notes: "Внутренняя заметка",
      is_published: true,
      photo_count: 2,
      cover_id: "p1",
      created_at: "2026-12-01T10:00:00Z",
      photos: [makePhoto("p1", "w-pub", 0), makePhoto("p2", "w-pub", 1)],
    };

    const calls: Array<{ method: string; url: string; body?: unknown }> = [];
    const onSaved = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const method = init?.method ?? "GET";
        if (url === "/api/pricing/materials?kind=glass") return Response.json({ items: [] });
        calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : undefined });
        return Response.json({ ok: true });
      }),
    );

    await act(async () => {
      root.render(<GalleryEditor initData={auth} initial={existing} onClose={vi.fn()} onSaved={onSaved} />);
      await flushAsync();
    });

    expect(container.textContent).toContain("Опубликовано");
    expect(container.textContent).toContain("Сохранить изменения");
    expect(container.textContent).toContain("Скрыть в черновик");

    act(() => {
      setInputValue(container.querySelector<HTMLInputElement>('input[placeholder*="Чёрный профиль"]')!, "Новое описание");
      buttonByText("Сделать главным")!.click();
    });

    await act(async () => {
      buttonByText("Сохранить изменения")!.click();
      await flushAsync();
    });

    expect(calls).toHaveLength(2);
    expect(calls[0].method).toBe("PATCH");
    expect(calls[0].url).toBe("/api/gallery/works/w-pub");
    expect(calls[0].body).not.toHaveProperty("is_published");
    expect(calls[0].body).toEqual(expect.objectContaining({ title: "Новое описание", shape: "Г-образная" }));
    expect(calls[1]).toEqual({
      method: "POST",
      url: "/api/gallery/works/w-pub/cover",
      body: { photo_id: "p2" },
    });
    expect(onSaved).toHaveBeenCalledTimes(1);

    // Explicit unpublish
    calls.length = 0;
    await act(async () => {
      buttonByText("Скрыть в черновик")!.click();
      await flushAsync();
    });
    expect(calls).toEqual([
      {
        method: "PATCH",
        url: "/api/gallery/works/w-pub",
        body: expect.objectContaining({ title: "Новое описание", is_published: false }),
      },
    ]);
  });

  it("requires inline confirmation before immediately deleting an existing photo", async () => {
    const existing: GalleryWork = {
      id: "w-del",
      partition_type: "fixed",
      shape: null,
      glass_type: null,
      matting: null,
      title: "Стационарная в офис",
      notes: "",
      is_published: false,
      photo_count: 1,
      cover_id: "p-del",
      created_at: "2026-12-01T10:00:00Z",
      photos: [makePhoto("p-del", "w-del", 0)],
    };

    const deleteCalls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url === "/api/pricing/materials?kind=glass") return Response.json({ items: [] });
        if (init?.method === "DELETE") {
          deleteCalls.push(url);
          return Response.json({ ok: true });
        }
        throw new Error(`Unexpected: ${init?.method} ${url}`);
      }),
    );

    await act(async () => {
      root.render(<GalleryEditor initData={auth} initial={existing} onClose={vi.fn()} onSaved={vi.fn()} />);
      await flushAsync();
    });

    act(() => {
      buttonByText("Удалить")!.click();
    });
    expect(deleteCalls).toHaveLength(0);
    expect(container.textContent).toContain("Удалить это фото сразу?");

    act(() => {
      const cancelBtn = Array.from(container.querySelectorAll<HTMLButtonElement>(".ge-confirm-box button")).find((el) =>
        el.textContent?.includes("Отмена"),
      )!;
      cancelBtn.click();
    });
    expect(deleteCalls).toHaveLength(0);

    act(() => {
      buttonByText("Удалить")!.click();
    });
    await act(async () => {
      const confirmBtn = Array.from(container.querySelectorAll<HTMLButtonElement>(".ge-confirm-box button")).find((el) =>
        el.textContent?.includes("Удалить фото"),
      )!;
      confirmBtn.click();
      await flushAsync();
    });

    expect(deleteCalls).toEqual(["/api/gallery/photos/p-del"]);
    expect(container.querySelector('img[data-photo-id="p-del"]')).toBeNull();
  });
});
