import { useEffect, useRef, useState } from "react";

type Props = {
  label: string;
  question: string;
  confirmLabel: string;
  onConfirm: () => void;
  disabled?: boolean;
  tone?: "danger" | "primary" | "secondary";
};

/** One tap opens the question in place, the second tap acts. A tap outside or Escape folds it back. */
export default function ConfirmButton({
  label, question, confirmLabel, onConfirm, disabled = false, tone = "danger",
}: Props) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const opener = useRef<HTMLButtonElement>(null);
  const keep = useRef<HTMLButtonElement>(null);
  const wasOpen = useRef(false);

  useEffect(() => {
    if (open) keep.current?.focus();
    else if (wasOpen.current) opener.current?.focus();
    wasOpen.current = open;
    if (!open) return;
    const outside = (event: Event) => {
      if (!box.current?.contains(event.target as Node)) setOpen(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);

  if (!open) {
    return (
      <button ref={opener} type="button" disabled={disabled} aria-expanded={false}
        className={tone === "danger" ? "btn btn-quiet-stop" : `btn btn-${tone}`}
        onClick={() => setOpen(true)}>
        {label}
      </button>
    );
  }
  return (
    <div ref={box} className={`ask is-${tone}`} role="group" aria-label={question}>
      <p>{question}</p>
      <div className="ask-actions">
        <button type="button" disabled={disabled} className={tone === "danger" ? "btn btn-stop" : "btn btn-primary"}
          onClick={() => { setOpen(false); onConfirm(); }}>
          {confirmLabel}
        </button>
        <button ref={keep} type="button" className="btn btn-secondary" onClick={() => setOpen(false)}>Не менять</button>
      </div>
    </div>
  );
}
