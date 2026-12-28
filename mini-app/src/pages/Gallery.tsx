import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, apiDelete, apiGet, apiPatch, type ApiAuth } from "../api/client";
import Spinner from "../components/Spinner";
import GalleryEditor from "./GalleryEditor";
import {
  PARTITION_LABELS,
  PrivatePhoto,
  SHAPE_OPTIONS,
  type GalleryWork,
  type PartitionType,
  type ShapeType,
} from "./galleryShared";
import { mattingLabel } from "./matting";
import "./Gallery.css";

type PublishFilter = "all" | "published" | "draft";

type EditorState = {
  initial: GalleryWork | null;
} | null;

const PARTITION_TYPES: PartitionType[] = [
  "sliding_2",
  "sliding_3",
  "sliding_4",
  "sliding_5",
  "sliding_6",
  "swing",
  "fixed",
];

function pluralRu(n: number, one: string, few: string, many: string): string {
  const mod100 = Math.abs(n) % 100;
  const mod10 = mod100 % 10;
  if (mod100 >= 11 && mod100 <= 19) return many;
  if (mod10 === 1) return one;
  if (mod10 >= 2 && mod10 <= 4) return few;
  return many;
}

function getPhotoCount(work: GalleryWork): number {
  return typeof work.photo_count === "number"
    ? work.photo_count
    : (work.photos?.length ?? 0);
}

function getCoverId(work: GalleryWork): string | undefined {
  return work.cover_id ?? work.photos?.[0]?.id;
}

function getErrorMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError && /[а-яё]/i.test(err.detail)) {
    return err.detail;
  }
  return fallback;
}

function PlusIcon() {
  return (
    <svg
      className="gl-icon"
      width="16"
      height="16"
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      aria-hidden="true"
    >
      <path d="M8 3v10M3 8h10" />
    </svg>
  );
}

function SearchIcon() {
  return (
    <svg
      className="gl-search-icon"
      width="16"
      height="16"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <circle cx="11" cy="11" r="7" />
      <path d="M20 20l-4.2-4.2" />
    </svg>
  );
}

function CloseIcon() {
  return (
    <svg
      width="14"
      height="14"
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      aria-hidden="true"
    >
      <path d="M4 4l8 8M12 4l-8 8" />
    </svg>
  );
}

function FilterIcon() {
  return (
    <svg
      width="16"
      height="16"
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      aria-hidden="true"
    >
      <path d="M2.5 6h3m4 0h8M2.5 14h8m4 0h3" />
      <circle cx="7.5" cy="6" r="2" />
      <circle cx="12.5" cy="14" r="2" />
    </svg>
  );
}

function CameraIcon({ size = 14 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M4 8.5A2 2 0 0 1 6 6.5h2l1.4-2h5.2l1.4 2H18a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2z" />
      <circle cx="12" cy="12.5" r="3.2" />
    </svg>
  );
}

function PartitionGlyph({ type }: { type: PartitionType }) {
  return (
    <svg
      className="gl-partition-glyph"
      width="18"
      height="14"
      viewBox="0 0 20 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.35"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <rect x="1.5" y="2" width="17" height="12" rx="1" />
      {type === "fixed" && <path d="M10 2v12M1.5 8h17" strokeOpacity="0.55" />}
      {type === "swing" && <path d="M8 2v12M13 2v12M13 3.5L8 8l5 4.5" strokeOpacity="0.7" />}
      {type === "sliding_2" && (
        <>
          <path d="M10 2v12" />
          <path d="M6.5 8h7M12 6.5L13.5 8 12 9.5" />
        </>
      )}
      {type === "sliding_3" && (
        <>
          <path d="M7.2 2v12M12.8 2v12" />
          <path d="M8.5 8h3" strokeOpacity="0.7" />
        </>
      )}
      {type === "sliding_4" && (
        <>
          <path d="M5.75 2v12M10 2v12M14.25 2v12" />
          <path d="M4 8h12" strokeOpacity="0.5" />
        </>
      )}
      {type === "sliding_5" && <path d="M4.9 2v12M8.3 2v12M11.7 2v12M15.1 2v12" />}
      {type === "sliding_6" && <path d="M4.3 2v12M7.2 2v12M10 2v12M12.8 2v12M15.7 2v12" />}
    </svg>
  );
}

function PartitionBlueprint() {
  return (
    <svg
      className="gl-blueprint"
      viewBox="0 0 440 264"
      fill="none"
      role="img"
      aria-label="Схема трёхстворчатой стеклянной перегородки"
    >
      <defs>
        <linearGradient id="gl-glass-pane" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stopColor="#dfe5e9" stopOpacity="0.62" />
          <stop offset="55%" stopColor="#ffffff" stopOpacity="0.35" />
          <stop offset="100%" stopColor="#dfe5e9" stopOpacity="0.45" />
        </linearGradient>
        <linearGradient id="gl-glass-active" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor="#d5dde2" stopOpacity="0.78" />
          <stop offset="100%" stopColor="#f1f4f6" stopOpacity="0.6" />
        </linearGradient>
      </defs>

      {/* Top width dimension line */}
      <g stroke="#8b96a0" strokeWidth="0.9">
        <path d="M52 24h300" />
        <path d="M52 19v18M352 19v18" />
        <path d="M49 27l6-6M349 27l6-6" strokeWidth="1.05" />
        <path d="M152 21v6M252 21v6" strokeDasharray="2 2" strokeOpacity="0.75" />
      </g>
      <text
        x="202"
        y="17"
        textAnchor="middle"
        fill="#525c66"
        fontSize="10"
        fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
        letterSpacing="0.1em"
      >
        3 200
      </text>

      {/* Right height dimension line */}
      <g stroke="#8b96a0" strokeWidth="0.9">
        <path d="M388 46v184" />
        <path d="M372 46h21M372 230h21" />
        <path d="M385 49l6-6M385 233l6-6" strokeWidth="1.05" />
      </g>
      <text
        x="404"
        y="141"
        textAnchor="middle"
        fill="#525c66"
        fontSize="10"
        fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
        letterSpacing="0.1em"
        transform="rotate(-90 404 141)"
      >
        2 700
      </text>

      {/* Ceiling & floor slab lines */}
      <path d="M28 46h336" stroke="#aab4bd" strokeWidth="1" />
      <path d="M28 230h336" stroke="#14181c" strokeOpacity="0.45" strokeWidth="1.2" />
      <g stroke="#aab4bd" strokeWidth="0.85">
        <path d="M40 230l-5 8M62 230l-5 8M84 230l-5 8M106 230l-5 8M128 230l-5 8M150 230l-5 8M172 230l-5 8M194 230l-5 8M216 230l-5 8M238 230l-5 8M260 230l-5 8M282 230l-5 8M304 230l-5 8M326 230l-5 8M348 230l-5 8" />
      </g>

      {/* Upper sliding track rail */}
      <rect
        x="52"
        y="46"
        width="300"
        height="11"
        fill="#e2e7ea"
        stroke="#14181c"
        strokeWidth="1.15"
      />
      <path d="M56 51.5h292" stroke="#8b96a0" strokeWidth="0.75" />

      {/* Outer wall jambs */}
      <rect x="46" y="46" width="6" height="184" fill="#e2e7ea" stroke="#525c66" strokeWidth="0.9" />
      <rect x="352" y="46" width="6" height="184" fill="#e2e7ea" stroke="#525c66" strokeWidth="0.9" />

      {/* Panel 1 — fixed left */}
      <rect x="52" y="57" width="100" height="173" fill="url(#gl-glass-pane)" stroke="#14181c" strokeOpacity="0.72" strokeWidth="1.1" />
      <g stroke="#14181c" strokeOpacity="0.28" strokeWidth="0.9">
        <path d="M52 100h100M52 143h100M52 186h100" />
      </g>
      <path d="M64 166l30-80M74 176l34-90" stroke="#ffffff" strokeOpacity="0.72" strokeWidth="1.2" />

      {/* Panel 3 — fixed right */}
      <rect x="252" y="57" width="100" height="173" fill="url(#gl-glass-pane)" stroke="#14181c" strokeOpacity="0.72" strokeWidth="1.1" />
      <g stroke="#14181c" strokeOpacity="0.28" strokeWidth="0.9">
        <path d="M252 100h100M252 143h100M252 186h100" />
      </g>
      <path d="M276 168l30-82M286 178l34-92" stroke="#ffffff" strokeOpacity="0.72" strokeWidth="1.2" />

      {/* Panel 2 — sliding center leaf */}
      <rect
        x="146"
        y="57"
        width="112"
        height="171"
        fill="url(#gl-glass-active)"
        stroke="#14181c"
        strokeWidth="1.5"
      />
      {/* Top roller carriage brackets */}
      <rect x="160" y="49" width="14" height="5" rx="1" fill="#dfe5e9" stroke="#14181c" strokeWidth="0.95" />
      <rect x="230" y="49" width="14" height="5" rx="1" fill="#dfe5e9" stroke="#14181c" strokeWidth="0.95" />
      {/* Sliding leaf mullions */}
      <g stroke="#14181c" strokeOpacity="0.45" strokeWidth="1">
        <path d="M146 100h112M146 143h112M146 186h112" />
      </g>
      <path d="M168 175l36-96M180 183l38-102" stroke="#ffffff" strokeOpacity="0.78" strokeWidth="1.4" />

      {/* Recessed vertical handle bar */}
      <rect x="155" y="128" width="3" height="30" rx="1" fill="#14181c" />

      {/* Sliding motion indicator */}
      <g stroke="#14181c" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M174 212h56" />
        <path d="M180 208l-6 4 6 4M224 208l6 4-6 4" />
      </g>

      {/* Floor guide pin */}
      <rect x="198" y="226" width="8" height="4" fill="#14181c" />

      {/* Section label */}
      <text
        x="202"
        y="254"
        textAnchor="middle"
        fill="#525c66"
        fontSize="9.5"
        fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
        letterSpacing="0.14em"
      >
        ФАСАД 1 : 25 · 3 СТВОРКИ
      </text>
    </svg>
  );
}

function NoResultsIcon() {
  return (
    <svg
      width="26"
      height="26"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.4"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <circle cx="11" cy="11" r="7" />
      <path d="M20 20l-4.2-4.2M8.5 11h5" />
    </svg>
  );
}

export default function Gallery({ initData }: { initData: ApiAuth }) {
  const [works, setWorks] = useState<GalleryWork[]>([]);
  const [hasLoaded, setHasLoaded] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [filtersOpen, setFiltersOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<PublishFilter>("all");
  const [typeFilter, setTypeFilter] = useState<PartitionType | "all">("all");
  const [shapeFilter, setShapeFilter] = useState<ShapeType | "all">("all");

  const [editor, setEditor] = useState<EditorState>(() =>
    location.hash === "#gallery/add" ? { initial: null } : null
  );
  useEffect(() => {
    if (editor) window.scrollTo(0, 0);
    if (location.hash === "#gallery/add") history.replaceState(null, "", "#gallery");
  }, [editor]);

  useEffect(() => {
    const onHashChange = () => {
      if (location.hash === "#gallery/add") {
        setError(null);
        setEditor({ initial: null });
      }
    };
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  const [busyId, setBusyId] = useState<string | null>(null);
  const [busyAction, setBusyAction] = useState<"edit" | "toggle" | "delete" | null>(null);

  const mountedRef = useRef(true);
  const loadSeqRef = useRef(0);
  const openSeqRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const loadWorks = useCallback(async () => {
    const seq = ++loadSeqRef.current;
    setLoading(true);
    try {
      const res = await apiGet<{ items: GalleryWork[] }>("/api/gallery/works", initData);
      if (!mountedRef.current || seq !== loadSeqRef.current) return;
      setWorks(Array.isArray(res?.items) ? res.items : []);
      setHasLoaded(true);
      setError(null);
    } catch (err) {
      if (!mountedRef.current || seq !== loadSeqRef.current) return;
      setError(getErrorMessage(err, "Не удалось загрузить галерею работ."));
    } finally {
      if (mountedRef.current && seq === loadSeqRef.current) {
        setLoading(false);
      }
    }
  }, [initData]);

  useEffect(() => {
    void loadWorks();
  }, [loadWorks]);

  const counts = useMemo(() => {
    let published = 0;
    let draft = 0;
    let unphotographed = 0;
    for (const w of works) {
      if (w.is_published && getPhotoCount(w) > 0) published += 1;
      else if (w.is_published) unphotographed += 1;
      else draft += 1;
    }
    return { total: works.length, published, draft, unphotographed };
  }, [works]);

  const activeSelectCount = [statusFilter, typeFilter, shapeFilter].filter((v) => v !== "all").length;
  const hasActiveFilters = query.trim() !== "" || activeSelectCount > 0;

  const filteredWorks = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return works.filter((work) => {
      if (statusFilter === "published" && !work.is_published) return false;
      if (statusFilter === "draft" && work.is_published) return false;
      if (typeFilter !== "all" && work.partition_type !== typeFilter) return false;
      if (shapeFilter !== "all" && work.shape !== shapeFilter) return false;
      if (needle) {
        const hay = `${work.title ?? ""} ${work.object_type ?? ""}`.toLowerCase();
        if (!hay.includes(needle)) return false;
      }
      return true;
    });
  }, [works, query, statusFilter, typeFilter, shapeFilter]);

  function resetFilters() {
    setQuery("");
    setFiltersOpen(false);
    setStatusFilter("all");
    setTypeFilter("all");
    setShapeFilter("all");
  }

  function openCreate() {
    openSeqRef.current += 1;
    setError(null);
    setEditor({ initial: null });
  }

  async function openEdit(work: GalleryWork) {
    if (busyId !== null) return;
    const seq = ++openSeqRef.current;
    setBusyId(work.id);
    setBusyAction("edit");
    setError(null);
    try {
      const details = await apiGet<GalleryWork>(`/api/gallery/works/${work.id}`, initData);
      if (!mountedRef.current || seq !== openSeqRef.current) return;
      setEditor({
        initial: {
          ...details,
          photos: Array.isArray(details.photos) ? details.photos : [],
        },
      });
    } catch (err) {
      if (!mountedRef.current || seq !== openSeqRef.current) return;
      setError(getErrorMessage(err, "Не удалось открыть карточку работы."));
    } finally {
      if (mountedRef.current && seq === openSeqRef.current) {
        setBusyId(null);
        setBusyAction(null);
      }
    }
  }

  async function handleTogglePublish(work: GalleryWork) {
    if (busyId !== null) return;
    const photoCount = getPhotoCount(work);
    if (!work.is_published && photoCount === 0) return;

    setBusyId(work.id);
    setBusyAction("toggle");
    setError(null);
    try {
      await apiPatch<GalleryWork>(`/api/gallery/works/${work.id}`, initData, {
        is_published: !work.is_published,
      });
      await loadWorks();
    } catch (err) {
      if (!mountedRef.current) return;
      setError(getErrorMessage(err, "Не удалось изменить статус публикации."));
    } finally {
      if (mountedRef.current) {
        setBusyId(null);
        setBusyAction(null);
      }
    }
  }

  async function handleDelete(work: GalleryWork) {
    if (busyId !== null) return;
    const label = work.title?.trim() || work.object_type?.trim() || "Без названия";
    if (!window.confirm(`Удалить работу «${label}» и все её фото?`)) return;

    setBusyId(work.id);
    setBusyAction("delete");
    setError(null);
    try {
      await apiDelete(`/api/gallery/works/${work.id}`, initData);
      await loadWorks();
    } catch (err) {
      if (!mountedRef.current) return;
      setError(getErrorMessage(err, "Не удалось удалить работу."));
    } finally {
      if (mountedRef.current) {
        setBusyId(null);
        setBusyAction(null);
      }
    }
  }

  async function handleEditorSaved() {
    setEditor(null);
    resetFilters();
    window.scrollTo(0, 0);
    await loadWorks();
  }

  if (editor) {
    return (
      <GalleryEditor
        initData={initData}
        initial={editor.initial}
        onClose={() => {
          setEditor(null);
          void loadWorks();
        }}
        onSaved={() => void handleEditorSaved()}
      />
    );
  }

  const isEmpty = hasLoaded && works.length === 0;
  const showInitialLoadError = !hasLoaded && !loading && error !== null;

  return (
    <div className="gl-page page-stack">
      <header className="gl-header">
        <div className="gl-header-copy">
          <h2 className="gl-title">Галерея работ</h2>
          <p className="gl-subtitle" aria-live="polite">
            {works.length > 0
              ? [
                  `${counts.total} ${pluralRu(counts.total, "работа", "работы", "работ")}`,
                  `${counts.published} опубликовано`,
                  counts.unphotographed > 0 ? `${counts.unphotographed} без фото` : "",
                  `${counts.draft} ${pluralRu(counts.draft, "черновик", "черновика", "черновиков")}`,
                ]
                  .filter(Boolean)
                  .join(" · ")
              : "Снимки готовых перегородок для клиентов в WhatsApp."}
          </p>
        </div>
        {works.length > 0 && (
          <button
            type="button"
            className="btn btn-primary gl-primary-btn"
            onClick={openCreate}
            disabled={busyId !== null}
          >
            <PlusIcon />
            <span>Добавить работу</span>
          </button>
        )}
      </header>

      {error && (
        <div role="alert" className="gl-alert">
          <span className="gl-alert-text">{error}</span>
          <div className="gl-alert-actions">
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => void loadWorks()}
              disabled={loading}
            >
              Повторить
            </button>
            {hasLoaded && (
              <button
                type="button"
                className="gl-alert-dismiss"
                aria-label="Скрыть сообщение об ошибке"
                onClick={() => setError(null)}
              >
                <CloseIcon />
              </button>
            )}
          </div>
        </div>
      )}

      {loading && !hasLoaded ? (
        <Spinner />
      ) : showInitialLoadError ? null : isEmpty ? (
        <section className="gl-onboarding" aria-label="Начало работы с галереей">
          <div className="gl-onboarding-grid">
            <div className="gl-onboarding-visual">
              <PartitionBlueprint />
            </div>
            <div className="gl-onboarding-copy">
              <h3 className="gl-onboarding-title">Добавьте первую работу</h3>
              <p className="gl-onboarding-text">
                Загрузите фотографии одного объекта. Опубликованные работы бот показывает клиентам в WhatsApp, когда они выбирают похожую перегородку.
              </p>
              <button
                type="button"
                className="btn btn-primary gl-onboarding-cta"
                onClick={openCreate}
              >
                <PlusIcon />
                <span>Добавить работу</span>
              </button>
            </div>
          </div>

          <ol className="gl-onboarding-steps">
            <li>
              <span className="gl-step-num">1</span>
              <div>
                <strong>Выберите фото</strong>
                <span>Отметьте лучший общий план как обложку.</span>
              </div>
            </li>
            <li>
              <span className="gl-step-num">2</span>
              <div>
                <strong>Укажите перегородку и объект</strong>
                <span>Добавьте короткое описание для клиента без адресов и телефонов.</span>
              </div>
            </li>
            <li>
              <span className="gl-step-num">3</span>
              <div>
                <strong>Сохраните или опубликуйте</strong>
                <span>Черновик виден только вам. В WhatsApp работа попадёт после публикации.</span>
              </div>
            </li>
          </ol>
        </section>
      ) : (
        <>
          <section className="gl-toolbar" aria-label="Поиск и фильтры галереи">
            <div className="gl-search-wrap">
              <SearchIcon />
              <input
                type="search"
                className="gl-search-input"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Escape" && query) {
                    e.preventDefault();
                    setQuery("");
                  }
                }}
                placeholder="Найти работу"
                aria-label="Поиск по названию или объекту"
              />
              {query && (
                <button
                  type="button"
                  className="gl-search-clear"
                  aria-label="Очистить поиск"
                  onClick={() => setQuery("")}
                >
                  <CloseIcon />
                </button>
              )}
            </div>

            <button
              type="button"
              className={`gl-filter-toggle btn btn-secondary${activeSelectCount > 0 ? " is-active" : ""}`}
              aria-expanded={filtersOpen}
              aria-controls="gallery-filters"
              onClick={() => setFiltersOpen((open) => !open)}
            >
              <FilterIcon />
              <span>Фильтры{activeSelectCount > 0 ? ` (${activeSelectCount})` : ""}</span>
            </button>

            <div id="gallery-filters" className="gl-filter-row" data-open={filtersOpen}>
              <div
                className="gl-segmented"
                role="group"
                aria-label="Фильтр по публикации"
              >
                {(
                  [
                    ["all", "Все"],
                    ["published", "Опубликовано"],
                    ["draft", "Черновики"],
                  ] as const
                ).map(([value, label]) => (
                  <button
                    key={value}
                    type="button"
                    className="gl-segment"
                    aria-pressed={statusFilter === value}
                    onClick={() => setStatusFilter(value)}
                  >
                    {label}
                  </button>
                ))}
              </div>

              <select
                className="gl-select"
                aria-label="Фильтр по конструкции"
                value={typeFilter}
                onChange={(e) => setTypeFilter(e.target.value as PartitionType | "all")}
              >
                <option value="all">Все конструкции</option>
                {PARTITION_TYPES.map((type) => (
                  <option key={type} value={type}>
                    {PARTITION_LABELS[type]}
                  </option>
                ))}
              </select>

              <select
                className="gl-select"
                aria-label="Фильтр по форме"
                value={shapeFilter}
                onChange={(e) => setShapeFilter(e.target.value as ShapeType | "all")}
              >
                <option value="all">Все формы</option>
                {SHAPE_OPTIONS.map((shape) => (
                  <option key={shape} value={shape}>
                    {shape}
                  </option>
                ))}
              </select>

              {hasActiveFilters && (
                <button
                  type="button"
                  className="gl-reset-btn"
                  onClick={resetFilters}
                >
                  Сбросить
                </button>
              )}
            </div>
          </section>

          {filteredWorks.length === 0 ? (
            <div className="gl-no-results">
              <span className="gl-no-results-icon">
                <NoResultsIcon />
              </span>
              <p className="gl-no-results-title">Работы не найдены</p>
              <p className="gl-no-results-text">
                Попробуйте изменить запрос или сбросить выбранные фильтры.
              </p>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={resetFilters}
              >
                Сбросить фильтры
              </button>
            </div>
          ) : (
            <ul className="gl-grid" aria-label="Список работ">
              {filteredWorks.map((work) => {
                const photoCount = getPhotoCount(work);
                const coverId = getCoverId(work);
                const isBusy = busyId === work.id;
                const anyBusy = busyId !== null;
                const canPublish = work.is_published || photoCount > 0;
                const publishedWithoutPhotos = work.is_published && photoCount === 0;
                const materialLine = [work.glass_type, mattingLabel(work.matting)]
                  .filter(Boolean)
                  .join(" · ");
                const displayTitle = work.title?.trim() || "Без названия";

                const statusLabel = publishedWithoutPhotos
                  ? "Нет фото"
                  : work.is_published
                    ? "Опубликовано"
                    : "Черновик";
                const statusClass = publishedWithoutPhotos
                  ? "gl-status gl-status--warn"
                  : work.is_published
                    ? "gl-status gl-status--live"
                    : "gl-status gl-status--draft";

                return (
                  <li key={work.id} className="gl-grid-item">
                    <article className="gl-card" aria-busy={isBusy}>
                      <div
                        className="gl-media"
                        onClick={() => void openEdit(work)}
                      >
                        <div className="gl-media-fallback" aria-hidden="true">
                          <CameraIcon size={24} />
                          <span>{photoCount === 0 ? "Нет фото" : ""}</span>
                        </div>
                        {coverId && (
                          <PrivatePhoto
                            id={coverId}
                            className="gl-media-img"
                            alt={displayTitle}
                          />
                        )}
                        <div className="gl-media-overlay">
                          <span className={statusClass}>
                            <span className="gl-status-dot" aria-hidden="true" />
                            {statusLabel}
                          </span>
                          <span className="gl-photo-count">
                            <CameraIcon size={12} />
                            <span>{photoCount} фото</span>
                          </span>
                        </div>
                      </div>

                      <div className="gl-card-body">
                        {work.object_type && (
                          <p className="gl-card-eyebrow">{work.object_type}</p>
                        )}
                        <h3 className="gl-card-title">{displayTitle}</h3>
                        <p className="gl-card-spec">
                          <PartitionGlyph type={work.partition_type} />
                          <span>
                            {PARTITION_LABELS[work.partition_type]}
                            {work.shape ? ` · ${work.shape}` : ""}
                          </span>
                        </p>
                        {materialLine && (
                          <p className="gl-card-material">{materialLine}</p>
                        )}
                        {!work.is_published && photoCount === 0 && (
                          <p className="gl-card-note">
                            Добавьте фото, чтобы опубликовать в WhatsApp
                          </p>
                        )}
                      </div>

                      <div className="gl-card-footer">
                        <button
                          type="button"
                          className="gl-action gl-action--edit"
                          disabled={anyBusy}
                          onClick={() => void openEdit(work)}
                        >
                          {isBusy && busyAction === "edit" ? "Открытие…" : "Изменить"}
                        </button>
                        <button
                          type="button"
                          className="gl-action"
                          disabled={anyBusy || !canPublish}
                          title={
                            !canPublish
                              ? "Добавьте фото, чтобы опубликовать работу"
                              : undefined
                          }
                          onClick={() => void handleTogglePublish(work)}
                        >
                          {isBusy && busyAction === "toggle"
                            ? "Сохранение…"
                            : work.is_published
                              ? "Скрыть"
                              : "Опубликовать"}
                        </button>
                        <button
                          type="button"
                          className="gl-action gl-action--danger"
                          disabled={anyBusy}
                          onClick={() => void handleDelete(work)}
                        >
                          {isBusy && busyAction === "delete" ? "Удаление…" : "Удалить"}
                        </button>
                      </div>
                    </article>
                  </li>
                );
              })}
            </ul>
          )}
        </>
      )}
    </div>
  );
}
