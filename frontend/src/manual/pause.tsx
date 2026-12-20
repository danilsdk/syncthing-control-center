import { useState } from "react";
import type { ManualPause, Rule } from "../types";
import { formatTime } from "../ui";
import "./pause.css";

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
  const [invalid, setInvalid] = useState(false);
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
          const time = new Date(expiry).getTime();
          if (!(time > Date.now())) {
            setInvalid(true);
            return;
          }
          void submit({ ...target, mode, expires_at: new Date(time).toISOString() });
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
                  setInvalid(false);
                }} />
            </label>
          )}
          {mode === "override" && invalid && <p role="alert">Укажите время в будущем.</p>}
          <button type="submit" className="btn">
            {mode === "keep" ? "Отключить без команды" : "Отправить запрос"}
          </button>
        </fieldset>
      </form>
    </details>
  );
}
