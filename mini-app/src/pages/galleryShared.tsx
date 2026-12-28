import { useEffect, useRef, useState } from "react";
import { getAuthHeaders } from "../auth";

export type PartitionType = "fixed" | "swing" | "sliding_2" | "sliding_3" | "sliding_4" | "sliding_5" | "sliding_6";
export type ShapeType = "Прямая" | "Г-образная" | "П-образная" | "Пятиугольная";
export type Place = "room" | "office" | "bathroom";

export const PARTITION_LABELS: Record<PartitionType, string> = {
  sliding_2: "Раздвижная 2 створки",
  sliding_3: "Раздвижная 3 створки",
  sliding_4: "Раздвижная 4 створки",
  sliding_5: "Раздвижная 5 створок",
  sliding_6: "Раздвижная 6 створок",
  swing: "С распашной дверью",
  fixed: "Без двери",
};

export const PLACES: [Place, string][] = [["bathroom", "Ванная"], ["room", "Комната"], ["office", "Офис"]];

export const SHAPE_OPTIONS: ShapeType[] = ["Прямая", "Г-образная", "П-образная", "Пятиугольная"];

export type GalleryPhoto = {
  id: string;
  work_id: string;
  file_path: string;
  sort_order: number;
  width: number | null;
  height: number | null;
  size_bytes: number | null;
  url: string;
};

export type GalleryWork = {
  id: string;
  partition_type: PartitionType;
  place?: Place | null;
  shape: ShapeType | null;
  glass_type: string | null;
  matting: string | null;
  title: string;
  object_type?: string;
  notes: string;
  is_published: boolean;
  photo_count: number;
  cover_id?: string;
  created_at: string;
  photos?: GalleryPhoto[];
};

/** The gallery has no publicly accessible static file URLs. */
export function PrivatePhoto({ id, className, alt = "Пример работы", full = false }: {
  id: string; className: string; alt?: string; full?: boolean;
}) {
  const ref = useRef<HTMLImageElement>(null);
  const [source, setSource] = useState("");
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    let url = "";
    setSource("");
    setFailed(false);
    const load = async () => {
      try {
        const path = "/api/gallery/photos/" + encodeURIComponent(id) + (full ? "" : "?preview=true");
        const response = await fetch((import.meta.env.VITE_API_BASE_URL ?? "") + path, {
          headers: getAuthHeaders(), signal: controller.signal,
        });
        if (!response.ok) throw new Error("photo");
        const blob = await response.blob();
        if (controller.signal.aborted) return;
        url = URL.createObjectURL(blob);
        setSource(url);
      } catch {
        if (!controller.signal.aborted) setFailed(true);
      }
    };
    const observer = typeof IntersectionObserver === "undefined" ? null :
      new IntersectionObserver(entries => {
        if (entries.some(entry => entry.isIntersecting)) {
          observer?.disconnect();
          void load();
        }
      }, { rootMargin: "300px" });
    if (observer && ref.current) observer.observe(ref.current);
    else void load();
    return () => {
      observer?.disconnect();
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [id, full]);

  return (
    <img
      ref={ref}
      className={className}
      src={source || undefined}
      alt={failed ? "Фото недоступно" : source ? alt : ""}
      data-loaded={source ? "true" : "false"}
      data-failed={failed ? "true" : "false"}
      decoding="async"
    />
  );
}
