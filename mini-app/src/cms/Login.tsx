import { type FormEvent, useEffect, useState } from "react";
import { ApiError, requestOtp, verifyOtp } from "../api/client";
import { setAccessToken } from "../auth";

interface LoginProps {
  onSuccess: () => void;
}

type Step = "phone" | "otp";

/**
 * Strip everything except digits and a leading `+`.
 * Empty result => not a usable phone.
 */
export function normalizePhoneInput(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return "";
  const hasPlus = trimmed.startsWith("+");
  const digits = trimmed.replace(/\D+/g, "");
  if (!digits) return "";
  return hasPlus ? `+${digits}` : digits;
}

/**
 * Convert ApiError / unknown into a Russian, user-actionable message.
 * Includes the HTTP status when present so support can diagnose without devtools.
 */
export function describeApiError(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    if (err.status === 0) {
      return `${fallback} (сервер недоступен или CORS блокирует домен фронта)`;
    }
    if (err.status === 429) {
      return "Слишком много попыток. Подождите и повторите позже. (HTTP 429)";
    }
    if (err.status === 400) {
      return `Неверный формат данных: ${err.detail || "проверьте номер."} (HTTP 400)`;
    }
    if (err.status === 401) {
      return "Код неверный или срок его действия истёк. Проверьте код или запросите новый.";
    }
    if (err.status >= 500) {
      return `Сервер ответил ошибкой ${err.status}. Попробуйте через минуту.`;
    }
    return `${fallback} (HTTP ${err.status}: ${err.detail || "без деталей"})`;
  }
  const msg = err instanceof Error ? err.message : String(err);
  return `${fallback} (${msg})`;
}

export default function Login({ onSuccess }: LoginProps) {
  const [step, setStep] = useState<Step>("phone");
  const [phone, setPhone] = useState("");
  const [otp, setOtp] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const [wait, setWait] = useState(0);
  useEffect(() => {
    if (wait <= 0) return;
    const timer = window.setTimeout(() => setWait(wait - 1), 1000);
    return () => window.clearTimeout(timer);
  }, [wait]);

  const handleSendOtp = async (e?: FormEvent) => {
    e?.preventDefault();
    const normalized = normalizePhoneInput(phone);
    if (!/^\+?[1-9]\d{6,14}$/.test(normalized)) {
      setError("Введите номер с кодом страны.");
      return;
    }
    setLoading(true);
    setError("");
    try {
      await requestOtp(normalized);
      setPhone(normalized);
      setOtp("");
      setWait(60);
      setStep("otp");
    } catch (err) {
      setError(describeApiError(err, "Не удалось отправить код."));
    } finally {
      setLoading(false);
    }
  };

  const handleVerifyOtp = async (e: FormEvent) => {
    e.preventDefault();
    const code = otp.trim();
    if (code.length !== 8) {
      setError("Код должен содержать 8 цифр.");
      return;
    }
    setLoading(true);
    setError("");
    try {
      const token = await verifyOtp(phone, code);
      setAccessToken(token);
      onSuccess();
    } catch (err) {
      setError(describeApiError(err, "Неверный или просроченный код."));
    } finally {
      setLoading(false);
    }
  };

  return (
    <section className="browser-login" aria-labelledby="cms-login-title">
      <div className="login-brand">
        <svg aria-hidden="true" width="30" height="32" viewBox="0 0 30 32" fill="none" stroke="currentColor" strokeWidth="1.6">
          <path d="M2 29V3h17v26zM11 3v26M2 15h17M22 4l6 3v18l-6 3z"/>
        </svg>
        Мир Стекла
      </div>
      <h1 id="cms-login-title" className="browser-login-title">Вход в кабинет</h1>

      {step === "phone" ? (
        <>
          <p className="empty-state-text">
            Код приходит в WhatsApp только на номера сотрудников с доступом к кабинету.
          </p>
          <form className="browser-login-form" onSubmit={handleSendOtp}>
            <label className="form-group">
              <span className="form-label">Номер телефона</span>
              <input
                className="form-input"
                type="tel"
                autoComplete="tel"
                placeholder="+996 700 000 000"
                value={phone}
                onChange={(e) => setPhone(e.target.value)}
                disabled={loading}
              />
            </label>
            {error ? <p className="error-banner">{error}</p> : null}
            <button
              className="btn btn-primary"
              type="submit"
              disabled={loading || !phone.trim()}
            >
              {loading ? "Отправка..." : "Отправить код"}
            </button>
          </form>
        </>
      ) : (
        <>
          <p className="empty-state-text">
            Если номер <strong>{phone}</strong> есть в списке сотрудников, код придёт в WhatsApp. Введите 8 цифр.
          </p>
          <form className="browser-login-form" onSubmit={handleVerifyOtp}>
            <label className="form-group">
              <span className="form-label">Код подтверждения</span>
              <input
                className="form-input"
                type="text"
                inputMode="numeric"
                pattern="[0-9]{8}"
                maxLength={8}
                autoComplete="one-time-code"
                placeholder="12345678"
                value={otp}
                onChange={(e) =>
                  setOtp(e.target.value.replace(/\D/g, "").slice(0, 8))
                }
                disabled={loading}
              />
            </label>
            {error ? <p className="error-banner">{error}</p> : null}
            <button
              className="btn btn-primary"
              type="submit"
              disabled={loading || otp.length !== 8}
            >
              {loading ? "Проверка..." : "Войти"}
            </button>
            <p className="section-subtitle">Код не пришёл? Проверьте номер. Попросите владельца проверить доступ.</p>
            <button type="button" className="btn btn-secondary" disabled={loading || wait > 0} onClick={() => void handleSendOtp()}>
              {wait ? `Повторить через ${wait} с` : "Запросить новый код"}
            </button>
            <button
              className="btn btn-secondary"
              type="button"
              disabled={loading}
              onClick={() => {
                setStep("phone");
                setOtp("");
                setError("");
              }}
            >
              Изменить номер
            </button>
          </form>
        </>
      )}
    </section>
  );
}
