import { useState } from "react";
import type { ManualPause, Rule } from "../types";
import { formatTime } from "../ui";
import "./pause.css";

const minute = 60_000;
const day = 24 * 60 * minute;

function localExpiryInstants(value: string): number[] | null {
  const wallTime = Date.parse(value + "Z");
  if (Number.isNaN(wallTime)) return null;

  // Sample both sides of a clock change, then keep offsets valid at the resulting instant.
  const offsets = new Set(
    [-day, 0, day].map((delta) => new Date(wallTime + delta).getTimezoneOffset()),
  );
  return [...offsets].flatMap((offset) => {
    const instant = wallTime + offset * minute;
    return new Date(instant).getTimezoneOffset() === offset ? [instant] : [];
  }).sort((a, b) => a - b);
}

export function OverrideStatus({ rule }: { rule: Rule }) {
  const override = rule.pause_override;
  if (!override || Date.parse(override.expires_at) <= Date.now()) return null;
  return (
    <p className="hint">
      Временная цель · {override.desired_paused ? "пауза" : "обмен"}.
      Возврат к расписанию · {formatTime(override.expires_at, "medium")}.
    </p>
  );
}

export function ManualScheduleActions({
  rule,
  disabled,
  submit,
  turnOff,
}: {
  rule: Rule;
  disabled: boolean;
  submit: (request: ManualPause) => Promise<void>;
  turnOff: () => Promise<void>;
}) {
  const [mode, setMode] = useState<"override" | "disable_rule" | "keep">("override");
  const [paused, setPaused] = useState(true);
  const [expiry, setExpiry] = useState("");
  const [chosenExpiry, setChosenExpiry] = useState<number | null>(null);
  const [expiryError, setExpiryError] = useState("");
  const expiryInstants = localExpiryInstants(expiry);
  const now = Date.now();
  const showExpiryChoice =
    (expiryInstants?.filter((instant) => instant > now).length ?? 0) > 1 ||
    chosenExpiry !== null;

  return (
    <details className="manual-pause">
      <summary>Ручное управление этой копией</summary>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (disabled) return;
          if (mode === "keep") {
            void turnOff();
            return;
          }
          const target = {
            folder_id: rule.folder_id,
            rule_id: rule.id,
            expected_version: rule.version,
            desired_paused: paused,
          };
          if (mode === "disable_rule") {
            void submit({ ...target, mode });
            return;
          }
          if (expiryInstants === null) {
            setExpiryError("Укажите корректные дату и время.");
            return;
          }
          if (expiryInstants.length === 0) {
            setExpiryError("Этого местного времени нет из-за перевода часов. Выберите другое время.");
            return;
          }
          const submittedAt = Date.now();
          const instant = expiryInstants.find((value) =>
            value > submittedAt && (chosenExpiry === null || value === chosenExpiry),
          );
          if (instant === undefined) {
            setExpiryError("Укажите время в будущем.");
            return;
          }
          void submit({ ...target, mode, expires_at: new Date(instant).toISOString() });
        }}
      >
        <fieldset disabled={disabled}>
          <label>
            Действие с расписанием
            <select value={mode} onChange={(event) => {
              const value = event.currentTarget.value;
              if (value === "override" || value === "disable_rule" || value === "keep")
                setMode(value);
            }}>
              <option value="override">Временное исключение</option>
              <option value="disable_rule">Выключить и изменить паузу</option>
              <option value="keep">Выключить и оставить текущее состояние</option>
            </select>
          </label>
          {mode !== "keep" && (
            <label>
              Цель для этой копии
              <select value={paused ? "pause" : "resume"}
                onChange={(event) => setPaused(event.currentTarget.value === "pause")}>
                <option value="pause">Поставить на паузу</option>
                <option value="resume">Возобновить обмен</option>
              </select>
            </label>
          )}
          {mode === "override" && (
            <label>
              Окончание исключения по местному времени
              <input required type="datetime-local" value={expiry}
                onChange={(event) => {
                  setExpiry(event.currentTarget.value);
                  setChosenExpiry(null);
                  setExpiryError("");
                }} />
            </label>
          )}
          {mode === "override" && showExpiryChoice && (
            <label>
              Время окончания в повторившийся час
              <select required value={chosenExpiry ?? ""} onChange={(event) => {
                setChosenExpiry(Number(event.currentTarget.value));
                setExpiryError("");
              }}>
                <option value="" disabled>Выберите время</option>
                {expiryInstants?.map((instant, index) => (
                  <option key={instant} value={instant} disabled={instant <= now}>
                    {index === 0 ? "Первое, до перевода часов" : "Второе, после перевода часов"}
                  </option>
                ))}
              </select>
            </label>
          )}
          {mode === "override" && expiryError && <p role="alert">{expiryError}</p>}
          <button type="submit" className="btn">
            {mode === "keep" ? "Отключить без команды" : "Отправить запрос"}
          </button>
        </fieldset>
      </form>
    </details>
  );
}
