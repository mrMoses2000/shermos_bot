import { type FormEvent, useEffect, useRef, useState } from "react";
import { ApiError, requestOtp, verifyOtp } from "../api/client";
import { setAccessToken } from "../auth";
import "./Login.css";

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
  const [resent, setResent] = useState(false);

  const [wait, setWait] = useState(0);
  const phoneInputRef = useRef<HTMLInputElement>(null);
  const otpInputRef = useRef<HTMLInputElement>(null);
  const hasMountedRef = useRef(false);

  useEffect(() => {
    if (wait <= 0) return;
    const timer = window.setTimeout(() => setWait(wait - 1), 1000);
    return () => window.clearTimeout(timer);
  }, [wait]);

  useEffect(() => {
    if (!hasMountedRef.current) {
      hasMountedRef.current = true;
      return;
    }
    if (step === "otp") {
      otpInputRef.current?.focus();
    } else {
      phoneInputRef.current?.focus();
    }
  }, [step]);

  const handleSendOtp = async (e?: FormEvent) => {
    e?.preventDefault();
    const isResend = step === "otp";
    const normalized = normalizePhoneInput(phone);
    if (!/^\+?[1-9]\d{6,14}$/.test(normalized)) {
      setError("Введите номер с кодом страны.");
      return;
    }
    setLoading(true);
    setError("");
    setResent(false);
    try {
      await requestOtp(normalized);
      setPhone(normalized);
      setOtp("");
      setWait(60);
      if (isResend) {
        setResent(true);
        otpInputRef.current?.focus();
      } else {
        setStep("otp");
      }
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
    setResent(false);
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

  const handleChangePhone = () => {
    setStep("phone");
    setOtp("");
    setError("");
    setResent(false);
  };

  const onPhone = step === "phone";
  return (
    <main className="login" aria-labelledby="cms-login-title">
      <div className="login-panel">
        <div className="login-brand">
          <svg width="26" height="26" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <path d="M3 3h18v18H3zM12 3v18M3 9h18" stroke="currentColor" strokeWidth="2.2" />
          </svg>
          Мир Стекла
        </div>
        <form className="login-form" onSubmit={onPhone ? handleSendOtp : handleVerifyOtp} noValidate>
          <div>
            <h1 id="cms-login-title">{onPhone ? "Вход в кабинет" : "Введите код"}</h1>
            <p className="login-lead">
              {onPhone
                ? "Введите рабочий номер. Код для входа придёт в WhatsApp."
                : `Если номер ${phone} есть в списке сотрудников, код уже в WhatsApp.`}
            </p>
          </div>
          <label className="form-group">
            <span className="form-label">{onPhone ? "Номер телефона" : "Код из 8 цифр"}</span>
            {onPhone ? (
              <input ref={phoneInputRef} key="phone" className="form-input" type="tel" inputMode="tel" autoComplete="tel"
                placeholder="+996 700 000 000" value={phone} disabled={loading}
                aria-invalid={Boolean(error)} aria-describedby={error ? "login-error" : undefined}
                onChange={(e) => { setPhone(e.target.value); setError(""); }} />
            ) : (
              <input ref={otpInputRef} key="otp" className="form-input login-code" type="text" inputMode="numeric"
                pattern="[0-9]{8}" maxLength={8} autoComplete="one-time-code" value={otp} disabled={loading}
                aria-invalid={Boolean(error)} aria-describedby={error ? "login-error" : undefined}
                onChange={(e) => { setOtp(e.target.value.replace(/\D/g, "").slice(0, 8)); setError(""); setResent(false); }} />
            )}
          </label>
          {error && <p id="login-error" className="error-banner" role="alert">{error}</p>}
          {resent && !error && <p className="info-banner" role="status">Новый код запрошен. Проверьте WhatsApp.</p>}
          <button className="btn btn-primary" type="submit" disabled={loading || (onPhone ? !phone.trim() : otp.length !== 8)}>
            {onPhone ? (loading ? "Отправляем…" : "Получить код") : (loading ? "Проверяем…" : "Войти")}
          </button>
          {!onPhone && (
            <div className="acts">
              <button type="button" className="btn btn-secondary" disabled={loading || wait > 0} onClick={() => void handleSendOtp()}>
                {wait > 0 ? `Новый код через ${wait} с` : "Прислать новый код"}
              </button>
              <button type="button" className="btn btn-secondary" disabled={loading} onClick={handleChangePhone}>Изменить номер</button>
            </div>
          )}
        </form>
        <p className="note">Код не приходит? Владелец должен добавить ваш номер в список сотрудников.</p>
      </div>
      <img className="login-photo" src="/assets/partition-demo.webp" alt="" width="1440" height="1152" />
    </main>
  );
}
