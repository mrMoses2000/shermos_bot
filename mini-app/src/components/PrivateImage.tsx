import { useEffect, useState } from "react";
import { getAuthHeaders } from "../auth";

/** A picture that the server gives only to signed-in staff, so a plain address in <img> would not work. */
export default function PrivateImage({ path, alt }: { path: string; alt: string }) {
  const [source, setSource] = useState("");
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    let url = "";
    setSource("");
    setFailed(false);
    fetch((import.meta.env.VITE_API_BASE_URL ?? "") + path, { headers: getAuthHeaders(), signal: controller.signal })
      .then((response) => (response.ok ? response.blob() : Promise.reject(new Error("photo"))))
      .then((blob) => {
        if (controller.signal.aborted) return;
        url = URL.createObjectURL(blob);
        setSource(url);
      })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [path]);

  if (failed) return <span className="note">Фото не загрузилось. Обновите страницу.</span>;
  return <img src={source || undefined} alt={source ? alt : ""} decoding="async" />;
}
