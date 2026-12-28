import { useEffect, useId, useRef, useState, type ChangeEvent, type DragEvent, type KeyboardEvent } from "react";
import { ApiError, apiDelete, apiGet, apiPatch, apiPost, apiUpload, type ApiAuth } from "../api/client";
import {
  PARTITION_LABELS,
  PLACES,
  SHAPE_OPTIONS,
  PrivatePhoto,
  type GalleryPhoto,
  type GalleryWork,
  type PartitionType,
  type Place,
  type ShapeType,
} from "./galleryShared";
import { MATTING, mattingLabel } from "./matting";
import "./GalleryEditor.css";

const MAX_FILE_BYTES = 8 * 1024 * 1024;
const ALLOWED_MIME_TYPES = new Set(["image/jpeg", "image/png", "image/webp"]);
const ALLOWED_EXTENSIONS = /\.(jpe?g|png|webp)$/i;
const PARTITION_ORDER: PartitionType[] = ["sliding_2", "sliding_3", "sliding_4", "sliding_5", "sliding_6", "swing", "fixed"];
const OBJECT_SUGGESTIONS = ["Ванная", "Кухня-гостиная", "Гардеробная", "Спальня", "Офис", "Магазин"];

type LocalPhoto = {
  id: string;
  file: File;
  previewUrl: string;
  status: "pending" | "uploading" | "error";
  error: string | null;
};

type MainSelection =
  | { kind: "saved"; id: string }
  | { kind: "local"; id: string }
  | null;

type ActionIntent = "draft" | "publish" | "save" | "unpublish";

type UploadProgress = {
  current: number;
  total: number;
  fileName: string;
};

export type GalleryEditorProps = {
  initData: ApiAuth;
  initial: GalleryWork | null;
  onClose: () => void;
  onSaved: () => void;
};

/* ─── Thin architectural line SVGs ──────────────────────────────────── */

function BackIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M15 5l-7 7 7 7" />
    </svg>
  );
}

function CameraIcon({ size = 26 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 28 28" fill="none" stroke="currentColor" strokeWidth="1.45" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M4 9.5A2.5 2.5 0 0 1 6.5 7h2.7l1.5-2.2A1.5 1.5 0 0 1 11.9 4h4.2a1.5 1.5 0 0 1 1.2.8L18.8 7h2.7A2.5 2.5 0 0 1 24 9.5v11A2.5 2.5 0 0 1 21.5 23h-15A2.5 2.5 0 0 1 4 20.5v-11Z" />
      <circle cx="14" cy="14.5" r="4.25" />
      <path d="M20 10.5h.01" strokeWidth="2" />
    </svg>
  );
}

function UploadIcon() {
  return (
    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 15V5M7.5 9.5 12 5l4.5 4.5" />
      <path d="M4 16v2.5A1.5 1.5 0 0 0 5.5 20h13a1.5 1.5 0 0 0 1.5-1.5V16" />
    </svg>
  );
}

function LockIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <rect x="4" y="9" width="12" height="8" rx="2" />
      <path d="M7 9V6.5a3 3 0 0 1 6 0V9" />
    </svg>
  );
}

function ChevronIcon() {
  return (
    <svg className="ge-details-chevron" width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M5 7.5l5 5 5-5" />
    </svg>
  );
}

function PartitionSchematic({ type }: { type: PartitionType }) {
  if (type === "swing") {
    return (
      <svg className="ge-type-svg" viewBox="0 0 64 40" fill="none" stroke="currentColor" strokeWidth="1.35" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <rect x="4" y="5" width="56" height="30" rx="1.5" />
        <path d="M24 5v30M44 5v30" />
        <path d="M44 7 24 20l20 13" strokeOpacity="0.45" />
        <path d="M27.5 17v6" strokeWidth="1.7" />
      </svg>
    );
  }
  if (type === "fixed") {
    return (
      <svg className="ge-type-svg" viewBox="0 0 64 40" fill="none" stroke="currentColor" strokeWidth="1.35" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <rect x="4" y="5" width="56" height="30" rx="1.5" />
        <line x1="22" y1="5" x2="22" y2="35" strokeOpacity="0.45" />
        <line x1="42" y1="5" x2="42" y2="35" strokeOpacity="0.45" />
        <line x1="10" y1="27" x2="18" y2="13" strokeOpacity="0.3" />
      </svg>
    );
  }
  if (type === "sliding_2") {
    return (
      <svg className="ge-type-svg" viewBox="0 0 64 40" fill="none" stroke="currentColor" strokeWidth="1.35" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <line x1="3" y1="5" x2="61" y2="5" strokeWidth="1.7" />
        <rect x="5" y="8" width="28" height="27" rx="1" />
        <rect x="31" y="8" width="28" height="27" rx="1" strokeOpacity="0.6" />
        <path d="M13 21.5h12m0 0-3-3m3 3-3 3" strokeWidth="1.25" />
      </svg>
    );
  }
  if (type === "sliding_3") {
    return (
      <svg className="ge-type-svg" viewBox="0 0 64 40" fill="none" stroke="currentColor" strokeWidth="1.35" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <line x1="3" y1="5" x2="61" y2="5" strokeWidth="1.7" />
        <rect x="5" y="8" width="19" height="27" rx="1" />
        <rect x="22.5" y="8" width="19" height="27" rx="1" strokeOpacity="0.72" />
        <rect x="40" y="8" width="19" height="27" rx="1" strokeOpacity="0.48" />
        <path d="M11 21.5h8m0 0-2.5-2.5m2.5 2.5-2.5 2.5" strokeWidth="1.2" />
        <path d="M29 21.5h8m0 0-2.5-2.5m2.5 2.5-2.5 2.5" strokeWidth="1.2" strokeOpacity="0.8" />
      </svg>
    );
  }
  if (type === "sliding_5" || type === "sliding_6") {
    const leaves = type === "sliding_5" ? 5 : 6;
    return (
      <svg className="ge-type-svg" viewBox="0 0 64 40" fill="none" stroke="currentColor" strokeWidth="1.35" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <line x1="3" y1="5" x2="61" y2="5" strokeWidth="1.7" />
        {Array.from({ length: leaves }, (_, i) => (
          <rect key={i} x={4 + (i * 56) / leaves} y="8" width={56 / leaves} height="27" rx="1" />
        ))}
      </svg>
    );
  }
  return (
    <svg className="ge-type-svg" viewBox="0 0 64 40" fill="none" stroke="currentColor" strokeWidth="1.35" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <line x1="3" y1="5" x2="61" y2="5" strokeWidth="1.7" />
      <rect x="4" y="8" width="14.5" height="27" rx="1" strokeOpacity="0.48" />
      <rect x="17.5" y="8" width="14.5" height="27" rx="1" />
      <rect x="32" y="8" width="14.5" height="27" rx="1" />
      <rect x="45.5" y="8" width="14.5" height="27" rx="1" strokeOpacity="0.48" />
      <path d="M28 21.5h-6m0 0 2.3-2.3M22 21.5l2.3 2.3" strokeWidth="1.2" />
      <path d="M36 21.5h6m0 0-2.3-2.3M42 21.5l-2.3 2.3" strokeWidth="1.2" />
    </svg>
  );
}

function ShapeSchematic({ shape }: { shape: ShapeType }) {
  if (shape === "Прямая") {
    return (
      <svg className="ge-shape-svg" viewBox="0 0 20 14" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" aria-hidden="true">
        <path d="M2 7h16M2 4v6M18 4v6" />
      </svg>
    );
  }
  if (shape === "Г-образная") {
    return (
      <svg className="ge-shape-svg" viewBox="0 0 20 14" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M3 2.5v9h14" />
      </svg>
    );
  }
  return (
    <svg className="ge-shape-svg" viewBox="0 0 20 14" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M3 2.5v9h14v-9" />
    </svg>
  );
}

/* ─── Helpers ───────────────────────────────────────────────────────── */

function createPreviewUrl(file: File): string {
  if (typeof URL !== "undefined" && typeof URL.createObjectURL === "function") {
    return URL.createObjectURL(file);
  }
  return "";
}

function revokePreviewUrl(url: string): void {
  if (url && typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function") {
    URL.revokeObjectURL(url);
  }
}

function formatSizeMb(bytes: number): string {
  const mb = bytes / (1024 * 1024);
  return mb < 0.1 ? `${Math.max(1, Math.round(bytes / 1024))} КБ` : `${mb.toFixed(1).replace(".", ",")} МБ`;
}

function isAllowedImage(file: File): boolean {
  if (file.type) return ALLOWED_MIME_TYPES.has(file.type.toLowerCase());
  return ALLOWED_EXTENSIONS.test(file.name);
}

function formatApiError(err: unknown, fallback: string): string {
  if (err instanceof ApiError && /[а-яё]/i.test(err.detail)) return err.detail;
  return fallback;
}

function getInitialMain(photos: GalleryPhoto[]): MainSelection {
  return photos.length > 0 ? { kind: "saved", id: photos[0].id } : null;
}

function pickFallbackMain(saved: GalleryPhoto[], local: LocalPhoto[]): MainSelection {
  if (saved.length > 0) return { kind: "saved", id: saved[0].id };
  if (local.length > 0) return { kind: "local", id: local[0].id };
  return null;
}

/* ─── Component ─────────────────────────────────────────────────────── */

export default function GalleryEditor({ initData, initial, onClose, onSaved }: GalleryEditorProps) {
  const fileInputId = useId();
  const glassListId = useId();
  const objectListId = useId();
  const objectInputId = useId();
  const titleInputId = useId();
  const titleErrorId = useId();
  const partitionLabelId = useId();
  const shapeLabelId = useId();
  const glassInputId = useId();
  const mattingInputId = useId();
  const notesInputId = useId();
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const localSeqRef = useRef(0);
  const localPhotosRef = useRef<LocalPhoto[]>([]);

  const [workId, setWorkId] = useState<string | null>(initial?.id ?? null);
  const [isPublished, setIsPublished] = useState<boolean>(Boolean(initial?.is_published));
  const [savedPhotos, setSavedPhotos] = useState<GalleryPhoto[]>(() => initial?.photos ?? []);
  const [localPhotos, setLocalPhotos] = useState<LocalPhoto[]>([]);
  const [mainSelection, setMainSelection] = useState<MainSelection>(() =>
    getInitialMain(initial?.photos ?? []),
  );

  const [partitionType, setPartitionType] = useState<PartitionType>(
    initial?.partition_type ?? "sliding_2",
  );
  const [shape, setShape] = useState<ShapeType | "">(initial?.shape ?? "");
  const [objectType, setObjectType] = useState<string>(initial?.object_type ?? "");
  const [place, setPlace] = useState<Place | "">(initial?.place ?? "");
  const [title, setTitle] = useState<string>(initial?.title ?? "");
  const [glassType, setGlassType] = useState<string>(initial?.glass_type ?? "");
  const [matting, setMatting] = useState<string>(initial?.matting ?? "");
  const [notes, setNotes] = useState<string>(initial?.notes ?? "");
  const [glassOptions, setGlassOptions] = useState<string[]>([]);

  const [dragActive, setDragActive] = useState(false);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [activeAction, setActiveAction] = useState<string | null>(null);
  const [progress, setProgress] = useState<UploadProgress | null>(null);
  const [titleError, setTitleError] = useState<string | null>(null);
  const [validationError, setValidationError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    localPhotosRef.current = localPhotos;
  }, [localPhotos]);

  useEffect(() => {
    return () => {
      localPhotosRef.current.forEach((item) => revokePreviewUrl(item.previewUrl));
    };
  }, []);

  useEffect(() => {
    let ignore = false;
    apiGet<{ items?: { name: string }[] }>("/api/pricing/materials?kind=glass", initData)
      .then((res) => {
        if (!ignore && Array.isArray(res?.items)) {
          setGlassOptions(res.items.map((item) => item.name));
        }
      })
      .catch(() => {
        if (!ignore) setGlassOptions([]);
      });
    return () => {
      ignore = true;
    };
  }, [initData]);

  useEffect(() => {
    if (error || validationError) {
      document.querySelector(".ge-alerts")?.scrollIntoView?.({ block: "center" });
    }
  }, [error, validationError]);

  const hasChanges =
    Boolean(localPhotos.length) ||
    title !== (initial?.title ?? "") ||
    notes !== (initial?.notes ?? "") ||
    objectType !== (initial?.object_type ?? "") ||
    place !== (initial?.place ?? "") ||
    partitionType !== (initial?.partition_type ?? "sliding_2") ||
    shape !== (initial?.shape ?? "") ||
    glassType !== (initial?.glass_type ?? "") ||
    matting !== (initial?.matting ?? "") ||
    (mainSelection?.kind === "saved" && mainSelection.id !== savedPhotos[0]?.id);

  useEffect(() => {
    if (!hasChanges && !busy) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = true;
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [hasChanges, busy]);

  function closeEditor() {
    if (!hasChanges || window.confirm("Закрыть редактор? Несохранённые изменения пропадут.")) {
      onClose();
    }
  }

  const failedLocalPhotos = localPhotos.filter((item) => item.status === "error");
  const totalPhotosCount = savedPhotos.length + localPhotos.length;

  function isMainSaved(id: string): boolean {
    return mainSelection?.kind === "saved" && mainSelection.id === id;
  }

  function isMainLocal(id: string): boolean {
    return mainSelection?.kind === "local" && mainSelection.id === id;
  }

  function addFiles(fileList: FileList | File[]) {
    if (busy) return;
    const files = Array.from(fileList);
    if (files.length === 0) return;

    const accepted: LocalPhoto[] = [];
    const rejected: string[] = [];

    for (const file of files) {
      if (!isAllowedImage(file)) {
        rejected.push(`${file.name || "файл"} — нужен JPG, PNG или WebP`);
        continue;
      }
      if (file.size > MAX_FILE_BYTES) {
        rejected.push(`${file.name || "файл"} — больше 8 МБ`);
        continue;
      }
      localSeqRef.current += 1;
      accepted.push({
        id: `local-${localSeqRef.current}`,
        file,
        previewUrl: createPreviewUrl(file),
        status: "pending",
        error: null,
      });
    }

    if (rejected.length > 0) {
      setValidationError(`Не добавлено (${rejected.length}): ${rejected.join("; ")}.`);
    } else {
      setValidationError(null);
    }

    if (accepted.length > 0) {
      setLocalPhotos((prev) => [...prev, ...accepted]);
      setMainSelection((prev) => prev ?? { kind: "local", id: accepted[0].id });
      setNotice(null);
    }
  }

  function handleFileChange(e: ChangeEvent<HTMLInputElement>) {
    if (e.target.files) {
      addFiles(e.target.files);
    }
    e.target.value = "";
  }

  function handleDrop(e: DragEvent<HTMLLabelElement>) {
    e.preventDefault();
    setDragActive(false);
    if (busy) return;
    if (e.dataTransfer?.files?.length) {
      addFiles(e.dataTransfer.files);
    }
  }

  function handleDragOver(e: DragEvent<HTMLLabelElement>) {
    e.preventDefault();
    if (!busy) setDragActive(true);
  }

  function handleDragLeave() {
    setDragActive(false);
  }

  function handleDropzoneKeyDown(e: KeyboardEvent<HTMLLabelElement>) {
    if (busy) return;
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      fileInputRef.current?.click();
    }
  }

  function removeLocalPhoto(localId: string) {
    if (busy) return;
    const target = localPhotos.find((item) => item.id === localId);
    if (target) revokePreviewUrl(target.previewUrl);
    const nextLocal = localPhotos.filter((item) => item.id !== localId);
    setLocalPhotos(nextLocal);
    if (mainSelection?.kind === "local" && mainSelection.id === localId) {
      setMainSelection(pickFallbackMain(savedPhotos, nextLocal));
    }
  }

  async function confirmDeleteSavedPhoto(photoId: string) {
    if (busy) return;
    setBusy(true);
    setActiveAction(`delete-${photoId}`);
    setError(null);
    setNotice(null);
    try {
      await apiDelete(`/api/gallery/photos/${photoId}`, initData);
      const nextSaved = savedPhotos.filter((p) => p.id !== photoId);
      setSavedPhotos(nextSaved);
      setConfirmDeleteId(null);
      if (mainSelection?.kind === "saved" && mainSelection.id === photoId) {
        setMainSelection(pickFallbackMain(nextSaved, localPhotos));
      }
      if (!nextSaved.length) setIsPublished(false);
      setNotice(
        !nextSaved.length && isPublished
          ? "Последнее фото удалено. Работа переведена в черновик."
          : "Фото удалено.",
      );
    } catch (err) {
      setError(formatApiError(err, "Не удалось удалить фото. Повторите попытку."));
    } finally {
      setBusy(false);
      setActiveAction(null);
    }
  }

  async function uploadBatch(
    targetWorkId: string,
    items: LocalPhoto[],
    currentSaved: GalleryPhoto[],
    currentMain: MainSelection,
  ): Promise<{
    nextSaved: GalleryPhoto[];
    resolvedCoverId: string | null;
    failedCount: number;
    uploadedCount: number;
  }> {
    let nextSaved = [...currentSaved];
    let resolvedCoverId = currentMain?.kind === "saved" ? currentMain.id : null;
    let failedCount = 0;
    let uploadedCount = 0;

    for (let i = 0; i < items.length; i += 1) {
      const item = items[i];
      setProgress({ current: i + 1, total: items.length, fileName: item.file.name });
      setLocalPhotos((prev) =>
        prev.map((p) => (p.id === item.id ? { ...p, status: "uploading", error: null } : p)),
      );
      try {
        const res = await apiUpload<{ items?: GalleryPhoto[] }>(
          `/api/gallery/works/${targetWorkId}/photos`,
          initData,
          [item.file],
        );
        const uploaded = Array.isArray(res?.items) ? res.items[0] : undefined;
        if (!uploaded?.id) throw new Error("Missing photo id");
        nextSaved = [...nextSaved, uploaded];
        setSavedPhotos(nextSaved);
        if (currentMain?.kind === "local" && currentMain.id === item.id) {
          resolvedCoverId = uploaded.id;
          setMainSelection({ kind: "saved", id: uploaded.id });
        }
        revokePreviewUrl(item.previewUrl);
        setLocalPhotos((prev) => prev.filter((p) => p.id !== item.id));
        uploadedCount += 1;
      } catch (err) {
        const message = formatApiError(err, "Ошибка загрузки файла");
        setLocalPhotos((prev) =>
          prev.map((p) => (p.id === item.id ? { ...p, status: "error", error: message } : p)),
        );
        failedCount += 1;
      }
    }

    setProgress(null);
    return { nextSaved, resolvedCoverId, failedCount, uploadedCount };
  }

  function buildFieldsPayload() {
    return {
      partition_type: partitionType,
      shape: shape || null,
      glass_type: glassType.trim(),
      matting: matting.trim(),
      title: title.trim(),
      notes: notes.trim(),
      object_type: objectType.trim(),
      place: place || null,
    };
  }

  async function runSave(intent: ActionIntent) {
    if (busy) return;
    setError(null);
    setNotice(null);

    if (intent === "publish" && !totalPhotosCount) {
      setError("Добавьте хотя бы одно фото, чтобы опубликовать работу в WhatsApp.");
      return;
    }
    const trimmedTitle = title.trim();
    if (!trimmedTitle) {
      document.getElementById(titleInputId)?.focus();
      setTitleError("Укажите краткое описание работы для клиента.");
      return;
    }
    setTitleError(null);

    setBusy(true);
    setActiveAction(intent);
    setConfirmDeleteId(null);

    const fields = buildFieldsPayload();
    let currentWorkId = workId;
    let nextSaved = savedPhotos;
    let resolvedCoverId: string | null = mainSelection?.kind === "saved" ? mainSelection.id : null;

    try {
      if (!currentWorkId) {
        const created = await apiPost<GalleryWork>("/api/gallery/works", initData, {
          ...fields,
          is_published: false,
        });
        currentWorkId = created.id;
        setWorkId(created.id);
        setIsPublished(false);
        if (Array.isArray(created.photos) && created.photos.length > 0) {
          nextSaved = created.photos;
          setSavedPhotos(created.photos);
        }
      } else {
        await apiPatch<GalleryWork>(
          `/api/gallery/works/${currentWorkId}`,
          initData,
          intent === "unpublish" ? { ...fields, is_published: false } : fields,
        );
        if (intent === "unpublish") setIsPublished(false);
      }

      if (localPhotos.length > 0) {
        const uploadResult = await uploadBatch(currentWorkId, localPhotos, nextSaved, mainSelection);
        nextSaved = uploadResult.nextSaved;
        if (uploadResult.resolvedCoverId) {
          resolvedCoverId = uploadResult.resolvedCoverId;
        }
        if (uploadResult.failedCount > 0) {
          const base =
            isPublished && intent !== "unpublish"
              ? "Изменения сохранены."
              : "Карточка сохранена как черновик.";
          const publishNote = intent === "publish" ? " Публикация отложена." : "";
          setError(
            `${base} Не загружено фото: ${uploadResult.failedCount}.${publishNote} Повторите загрузку только для отмеченных файлов или уберите их.`,
          );
          return;
        }
      }

      if (
        resolvedCoverId &&
        nextSaved.length > 0 &&
        nextSaved[0].id !== resolvedCoverId &&
        nextSaved.some((p) => p.id === resolvedCoverId)
      ) {
        await apiPost(`/api/gallery/works/${currentWorkId}/cover`, initData, {
          photo_id: resolvedCoverId,
        });
        const chosen = nextSaved.find((p) => p.id === resolvedCoverId)!;
        nextSaved = [chosen, ...nextSaved.filter((p) => p.id !== resolvedCoverId)];
        setSavedPhotos(nextSaved);
      }

      if (intent === "publish") {
        await apiPatch<GalleryWork>(`/api/gallery/works/${currentWorkId}`, initData, {
          is_published: true,
        });
        setIsPublished(true);
      }

      onSaved();
    } catch (err) {
      setError(
        formatApiError(
          err,
          currentWorkId
            ? "Карточка сохранена, но не удалось завершить операцию. Повторите попытку."
            : "Не удалось сохранить работу. Проверьте поля и повторите.",
        ),
      );
    } finally {
      setProgress(null);
      setBusy(false);
      setActiveAction(null);
    }
  }

  async function retryFailedUploads() {
    if (busy || !workId || failedLocalPhotos.length === 0) return;
    setBusy(true);
    setActiveAction("retry");
    setError(null);
    setNotice(null);
    try {
      const result = await uploadBatch(workId, failedLocalPhotos, savedPhotos, mainSelection);
      if (result.failedCount > 0) {
        setError(
          `Не удалось загрузить ещё ${result.failedCount} фото. Проверьте файлы и повторите попытку.`,
        );
      } else {
        setNotice(
          isPublished
            ? "Все фото загружены. Нажмите «Сохранить изменения», чтобы обновить обложку и закрыть редактор."
            : "Все фото загружены. Теперь можно сохранить черновик или опубликовать работу.",
        );
      }
    } finally {
      setProgress(null);
      setBusy(false);
      setActiveAction(null);
    }
  }

  const previewSaved = mainSelection?.kind === "saved" ? savedPhotos.find((p) => p.id === mainSelection.id) : null;
  const previewLocal = mainSelection?.kind === "local" ? localPhotos.find((p) => p.id === mainSelection.id) : null;
  const previewKicker = objectType.trim();
  const previewTitle = title.trim();
  const previewSpecs = [
    shape || null,
    PARTITION_LABELS[partitionType],
    glassType.trim() || null,
    mattingLabel(matting) || null,
  ].filter(Boolean) as string[];

  const headingText = workId ? "Изменить работу" : "Новая работа";
  const hasInitialOptionalDetails = Boolean(initial?.shape || initial?.glass_type || initial?.matting);

  return (
    <form
      className="ge-root"
      aria-busy={busy}
      onSubmit={(e) => e.preventDefault()}
      noValidate
    >
      <header className="ge-topbar">
        <div className="ge-topbar-left">
          <button
            type="button"
            className="ge-back-btn"
            aria-label="Вернуться в галерею"
            disabled={busy}
            onClick={closeEditor}
          >
            <BackIcon />
          </button>
          <div className="ge-heading-group">
            <h2 className="ge-title">{headingText}</h2>
          </div>
        </div>
        <span
          className={`ge-status-pill ${isPublished ? "ge-status-pill--published" : "ge-status-pill--draft"}`}
        >
          <span className="ge-status-dot" aria-hidden="true" />
          {isPublished ? "Опубликовано" : "Черновик"}
        </span>
      </header>

      {(error || validationError || notice) && (
        <div className="ge-alerts">
          {error && (
            <div role="alert" className="ge-banner ge-banner--error">
              <span>{error}</span>
            </div>
          )}
          {validationError && (
            <div role="alert" className="ge-banner ge-banner--warning">
              <span>{validationError}</span>
            </div>
          )}
          {notice && (
            <div role="status" aria-live="polite" className="ge-banner ge-banner--notice">
              <span>{notice}</span>
            </div>
          )}
        </div>
      )}

      <div className="ge-layout">
        {/* ── Step 1: Photos ──────────────────────────────────────── */}
        <section className="ge-panel ge-area-photos" aria-label="Фотографии работы">
          <div className="ge-panel-header">
            <div className="ge-step-heading">
              <span className="ge-step-index">1.</span>
              <h3 className="ge-section-title">Фотографии</h3>
            </div>
            <span className="ge-section-meta">
              {totalPhotosCount > 0 ? `${totalPhotosCount} фото` : "JPG, PNG, WebP · до 8 МБ"}
            </span>
          </div>

          <label
            htmlFor={fileInputId}
            className={`ge-dropzone${dragActive ? " ge-dropzone--drag" : ""}${busy ? " ge-dropzone--disabled" : ""}${totalPhotosCount > 0 ? " ge-dropzone--compact" : ""}`}
            tabIndex={busy ? -1 : 0}
            aria-disabled={busy}
            onDragOver={handleDragOver}
            onDragLeave={handleDragLeave}
            onDrop={handleDrop}
            onKeyDown={handleDropzoneKeyDown}
          >
            <input
              ref={fileInputRef}
              id={fileInputId}
              className="ge-file-input"
              type="file"
              multiple
              accept="image/jpeg,image/png,image/webp"
              disabled={busy}
              onChange={handleFileChange}
            />
            <span className="ge-dropzone-icon">
              <UploadIcon />
            </span>
            <span className="ge-dropzone-copy">
              <span className="ge-dropzone-title">
                {totalPhotosCount > 0 ? "Добавить ещё фото" : "Выбрать фотографии"}
              </span>
              <span className="ge-dropzone-hint">
                Нажмите или перетащите снимки одного объекта. Первое станет обложкой.
              </span>
            </span>
          </label>

          {progress && (
            <div className="ge-progress" role="status" aria-live="polite">
              <div className="ge-progress-row">
                <span>
                  Загрузка {progress.current} из {progress.total}
                </span>
                <span className="ge-progress-name">{progress.fileName}</span>
              </div>
              <div
                className="ge-progress-track"
                role="progressbar"
                aria-valuemin={0}
                aria-valuemax={progress.total}
                aria-valuenow={progress.current}
                aria-label="Прогресс загрузки фотографий"
              >
                <div
                  className="ge-progress-fill"
                  style={{ width: `${Math.round((progress.current / progress.total) * 100)}%` }}
                />
              </div>
            </div>
          )}

          {failedLocalPhotos.length > 0 && workId && (
            <div className="ge-retry-bar">
              <span className="ge-retry-label">
                Не загружено файлов: {failedLocalPhotos.length}. Остальные уже сохранены.
              </span>
              <button
                type="button"
                className="ge-btn ge-btn-secondary ge-btn-sm"
                disabled={busy}
                onClick={() => void retryFailedUploads()}
              >
                {activeAction === "retry"
                  ? "Повтор…"
                  : `Повторить загрузку (${failedLocalPhotos.length})`}
              </button>
            </div>
          )}

          {totalPhotosCount > 0 && (
            <div className="ge-photo-grid">
              {savedPhotos.map((photo, index) => {
                const isMain = isMainSaved(photo.id);
                const confirming = confirmDeleteId === photo.id;
                const deleting = activeAction === `delete-${photo.id}`;
                return (
                  <article
                    key={photo.id}
                    className={`ge-photo-card${isMain ? " ge-photo-card--main" : ""}`}
                  >
                    <div className="ge-photo-media">
                      <PrivatePhoto
                        id={photo.id}
                        className="ge-photo-img"
                        alt={title.trim() || `Фото работы ${index + 1}`}
                      />
                      {isMain && <span className="ge-photo-badge">Главное</span>}
                    </div>
                    <div className="ge-photo-footer">
                      <span className="ge-photo-caption">
                        {photo.size_bytes ? `Сохранено · ${formatSizeMb(photo.size_bytes)}` : "Сохранено"}
                      </span>
                      <div className="ge-photo-actions">
                        <button
                          type="button"
                          className={`ge-chip-btn${isMain ? " ge-chip-btn--active" : ""}`}
                          disabled={busy || isMain}
                          aria-pressed={isMain}
                          onClick={() => setMainSelection({ kind: "saved", id: photo.id })}
                        >
                          {isMain ? "Обложка" : "Сделать главным"}
                        </button>
                        <button
                          type="button"
                          className="ge-chip-btn ge-chip-btn--danger"
                          disabled={busy}
                          onClick={() => setConfirmDeleteId(confirming ? null : photo.id)}
                        >
                          Удалить
                        </button>
                      </div>
                    </div>
                    {confirming && (
                      <div className="ge-confirm-box" role="region" aria-label="Подтверждение удаления фото">
                        <p className="ge-confirm-text">
                          Удалить это фото сразу?{" "}
                          {isPublished && savedPhotos.length === 1
                            ? "Работа станет черновиком."
                            : "Действие нельзя отменить."}
                        </p>
                        <div className="ge-photo-actions">
                          <button
                            type="button"
                            className="ge-chip-btn ge-btn-danger-solid"
                            disabled={busy}
                            onClick={() => void confirmDeleteSavedPhoto(photo.id)}
                          >
                            {deleting ? "Удаление…" : "Удалить фото"}
                          </button>
                          <button
                            type="button"
                            className="ge-chip-btn"
                            disabled={busy}
                            onClick={() => setConfirmDeleteId(null)}
                          >
                            Отмена
                          </button>
                        </div>
                      </div>
                    )}
                  </article>
                );
              })}

              {localPhotos.map((item) => {
                const isMain = isMainLocal(item.id);
                const isError = item.status === "error";
                const isUploading = item.status === "uploading";
                return (
                  <article
                    key={item.id}
                    className={`ge-photo-card${isMain ? " ge-photo-card--main" : ""}${isError ? " ge-photo-card--error" : ""}`}
                  >
                    <div className="ge-photo-media">
                      {item.previewUrl ? (
                        <img className="ge-photo-img" src={item.previewUrl} alt={item.file.name} />
                      ) : (
                        <div className="ge-preview-empty">
                          <CameraIcon size={22} />
                        </div>
                      )}
                      {isError ? (
                        <span className="ge-photo-badge ge-photo-badge--error">Ошибка</span>
                      ) : isUploading ? (
                        <span className="ge-photo-badge ge-photo-badge--uploading">Загрузка…</span>
                      ) : isMain ? (
                        <span className="ge-photo-badge">Главное</span>
                      ) : (
                        <span className="ge-photo-badge ge-photo-badge--local">Новое</span>
                      )}
                    </div>
                    <div className="ge-photo-footer">
                      <span className="ge-photo-caption" title={item.file.name}>
                        {item.file.name} · {formatSizeMb(item.file.size)}
                      </span>
                      {isError && item.error && (
                        <span className="ge-photo-error-text">{item.error}</span>
                      )}
                      <div className="ge-photo-actions">
                        <button
                          type="button"
                          className={`ge-chip-btn${isMain ? " ge-chip-btn--active" : ""}`}
                          disabled={busy || isMain}
                          aria-pressed={isMain}
                          onClick={() => setMainSelection({ kind: "local", id: item.id })}
                        >
                          {isMain ? "Обложка" : "Сделать главным"}
                        </button>
                        <button
                          type="button"
                          className="ge-chip-btn ge-chip-btn--danger"
                          disabled={busy}
                          onClick={() => removeLocalPhoto(item.id)}
                        >
                          Убрать
                        </button>
                      </div>
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </section>

        {/* ── Step 2: Partition, object, description & optional details ── */}
        <section className="ge-panel ge-area-fields" aria-label="Параметры работы">
          <div className="ge-panel-header">
            <div className="ge-step-heading">
              <span className="ge-step-index">2.</span>
              <h3 className="ge-section-title">О перегородке</h3>
            </div>
            <span className="ge-section-meta">Без адреса и телефона клиента</span>
          </div>

          <div className="ge-field">
            <span className="ge-label" id={partitionLabelId}>
              Тип конструкции
            </span>
            <div className="ge-type-grid" role="radiogroup" aria-labelledby={partitionLabelId}>
              {PARTITION_ORDER.map((type) => {
                const selected = partitionType === type;
                return (
                  <button
                    key={type}
                    type="button"
                    role="radio"
                    aria-checked={selected}
                    disabled={busy}
                    className="ge-type-card"
                    onClick={() => setPartitionType(type)}
                  >
                    <PartitionSchematic type={type} />
                    <span className="ge-type-label">{PARTITION_LABELS[type]}</span>
                  </button>
                );
              })}
            </div>
          </div>

          <div className="ge-field">
            <div className="ge-label-row">
              <span className="ge-label" id="ge-place-label">Где установлено</span>
            </div>
            <div className="ge-pill-row" role="radiogroup" aria-labelledby="ge-place-label">
              {PLACES.map(([id, label]) => (
                <button key={id} type="button" role="radio" aria-checked={place === id} disabled={busy}
                  className="ge-pill" onClick={() => setPlace(place === id ? "" : id)}>
                  {label}
                </button>
              ))}
            </div>
            <span className="ge-field-hint">Работы из ванной бот показывает только тем, кто заказывает душевую или шторку.</span>
          </div>

          <div className="ge-field">
            <div className="ge-label-row">
              <label htmlFor={objectInputId} className="ge-label">
                Объект
              </label>
              <span className="ge-label-meta">необязательно</span>
            </div>
            <input
              id={objectInputId}
              className="ge-input"
              type="text"
              list={objectListId}
              maxLength={80}
              disabled={busy}
              value={objectType}
              onChange={(e) => setObjectType(e.target.value)}
              placeholder="Например, кухня-гостиная"
            />
            <datalist id={objectListId}>
              {OBJECT_SUGGESTIONS.map((item) => (
                <option key={item} value={item} />
              ))}
            </datalist>
            <div className="ge-pill-row" aria-label="Популярные типы объектов">
              {OBJECT_SUGGESTIONS.map((item) => (
                <button
                  key={item}
                  type="button"
                  className="ge-pill"
                  disabled={busy}
                  aria-pressed={objectType === item}
                  onClick={() => setObjectType(objectType === item ? "" : item)}
                >
                  {item}
                </button>
              ))}
            </div>
          </div>

          <div className="ge-field">
            <div className="ge-label-row">
              <label htmlFor={titleInputId} className="ge-label">
                Краткое описание для клиента
              </label>
              <span className="ge-label-meta">{title.length}/200</span>
            </div>
            <input
              id={titleInputId}
              className={`ge-input${titleError ? " ge-input--error" : ""}`}
              type="text"
              required
              maxLength={200}
              disabled={busy}
              aria-invalid={Boolean(titleError)}
              aria-describedby={titleError ? titleErrorId : undefined}
              value={title}
              onChange={(e) => {
                setTitle(e.target.value);
                if (titleError) setTitleError(null);
              }}
              placeholder="Чёрный профиль, проход 90 см"
            />
            {titleError ? (
              <span id={titleErrorId} role="alert" className="ge-field-error">
                {titleError}
              </span>
            ) : (
              <span className="ge-field-hint">
                Эта строка появится под фото, когда бот отправит работу клиенту.
              </span>
            )}
          </div>

          <details className="ge-details" open={hasInitialOptionalDetails}>
            <summary className="ge-details-summary">
              <span>Форма, стекло и матировка</span>
              <span className="ge-details-right">
                <span className="ge-details-opt">по желанию</span>
                <ChevronIcon />
              </span>
            </summary>
            <div className="ge-details-body">
              <div className="ge-field">
                <div className="ge-label-row">
                  <span className="ge-label" id={shapeLabelId}>
                    Форма
                  </span>
                </div>
                <div className="ge-pill-row" role="radiogroup" aria-labelledby={shapeLabelId}>
                  {SHAPE_OPTIONS.map((option) => {
                    const selected = shape === option;
                    return (
                      <button
                        key={option}
                        type="button"
                        role="radio"
                        aria-checked={selected}
                        disabled={busy}
                        className="ge-pill"
                        onClick={() => setShape(selected ? "" : option)}
                      >
                        <ShapeSchematic shape={option} />
                        <span>{option}</span>
                      </button>
                    );
                  })}
                  <button
                    type="button"
                    role="radio"
                    aria-checked={shape === ""}
                    disabled={busy}
                    className="ge-pill"
                    onClick={() => setShape("")}
                  >
                    Не указана
                  </button>
                </div>
              </div>

              <div className="ge-field-row">
                <div className="ge-field">
                  <div className="ge-label-row">
                    <label htmlFor={glassInputId} className="ge-label">
                      Стекло
                    </label>
                  </div>
                  <input
                    id={glassInputId}
                    maxLength={120}
                    className="ge-input"
                    type="text"
                    list={glassListId}
                    disabled={busy}
                    value={glassType}
                    onChange={(e) => setGlassType(e.target.value)}
                    placeholder="Выберите или введите"
                  />
                  <datalist id={glassListId}>
                    {glassOptions.map((name) => (
                      <option key={name} value={name} />
                    ))}
                  </datalist>
                </div>

                <div className="ge-field">
                  <div className="ge-label-row">
                    <label htmlFor={mattingInputId} className="ge-label">
                      Матировка
                    </label>
                  </div>
                  <select
                    id={mattingInputId}
                    className="ge-input ge-select"
                    disabled={busy}
                    value={matting}
                    onChange={(e) => setMatting(e.target.value)}
                  >
                    <option value="">Не указана</option>
                    {Object.entries(MATTING).map(([key, label]) => (
                      <option key={key} value={key}>
                        {label}
                      </option>
                    ))}
                    {matting && !MATTING[matting] && (
                      <option value={matting}>{matting}</option>
                    )}
                  </select>
                </div>
              </div>
            </div>
          </details>

          <details className="ge-details" open={Boolean(initial?.notes)}>
            <summary className="ge-details-summary">
              <span className="ge-details-title">
                <LockIcon />
                <span>Заметки для сотрудников</span>
              </span>
              <span className="ge-details-right">
                <span className="ge-details-opt">только для команды</span>
                <ChevronIcon />
              </span>
            </summary>
            <div className="ge-details-body">
              <label htmlFor={notesInputId} className="ge-private-hint">
                Внутренние детали монтажа и замера. Клиент этот текст не увидит.
              </label>
              <textarea
                id={notesInputId}
                className="ge-textarea"
                maxLength={2000}
                disabled={busy}
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
                placeholder="Особенности проёма, фурнитура, сроки…"
              />
            </div>
          </details>
        </section>

        {/* ── Live WhatsApp client preview ────────────────────────── */}
        <section className="ge-panel ge-area-preview" aria-label="Предпросмотр для клиента">
          <div className="ge-panel-header">
            <div className="ge-step-heading">
              <span className="ge-step-index">3.</span>
              <h3 className="ge-section-title">Так увидит клиент</h3>
            </div>
            <span className="ge-section-meta">
              {isPublished ? "Сейчас в WhatsApp" : "После публикации"}
            </span>
          </div>

          <article className="ge-preview-card">
            <div className="ge-preview-media">
              {previewSaved ? (
                <PrivatePhoto
                  id={previewSaved.id}
                  className="ge-preview-img"
                  alt={previewTitle || "Обложка работы"}
                />
              ) : previewLocal && previewLocal.previewUrl ? (
                <img
                  className="ge-preview-img"
                  src={previewLocal.previewUrl}
                  alt={previewTitle || "Обложка работы"}
                />
              ) : (
                <div className="ge-preview-empty">
                  <CameraIcon size={26} />
                  <span>Здесь появится выбранная обложка</span>
                </div>
              )}
            </div>
            <div className="ge-preview-body">
              {previewKicker && <span className="ge-preview-kicker">{previewKicker}</span>}
              <p className={`ge-preview-title${previewTitle ? "" : " ge-preview-title--placeholder"}`}>
                {previewTitle || "Описание появится здесь"}
              </p>
              <div className="ge-preview-specs">
                {previewSpecs.map((spec, index) => (
                  <span key={index} className="ge-preview-tag">
                    {spec}
                  </span>
                ))}
              </div>
            </div>
          </article>
        </section>
      </div>

      {/* ── Explicit action footer ────────────────────────────────── */}
      <footer className="ge-actions">
        <div className="ge-actions-lead">
          <button
            type="button"
            className="ge-btn ge-btn-ghost ge-actions-cancel"
            disabled={busy}
            onClick={closeEditor}
          >
            Отмена
          </button>
          <span className="ge-actions-hint">
            {isPublished
              ? "Изменения сразу обновят карточку в каталоге."
              : "В WhatsApp работа попадёт только после нажатия кнопки публикации."}
          </span>
        </div>

        <div className="ge-actions-group">
          {isPublished ? (
            <>
              <button
                type="button"
                className="ge-btn ge-btn-secondary"
                disabled={busy}
                onClick={() => void runSave("unpublish")}
              >
                {activeAction === "unpublish" ? "Сохранение…" : "Скрыть в черновик"}
              </button>
              <button
                type="button"
                className="ge-btn ge-btn-primary"
                disabled={busy}
                onClick={() => void runSave("save")}
              >
                {activeAction === "save" ? "Сохранение…" : "Сохранить изменения"}
              </button>
            </>
          ) : (
            <>
              <button
                type="button"
                className="ge-btn ge-btn-secondary"
                disabled={busy}
                onClick={() => void runSave("draft")}
              >
                {activeAction === "draft" ? "Сохранение…" : "Сохранить черновик"}
              </button>
              <button
                type="button"
                className="ge-btn ge-btn-primary"
                disabled={busy}
                onClick={() => void runSave("publish")}
              >
                {activeAction === "publish" ? "Публикация…" : "Опубликовать в WhatsApp"}
              </button>
            </>
          )}
        </div>
      </footer>
    </form>
  );
}
