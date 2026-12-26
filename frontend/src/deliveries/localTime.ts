const clock = new Intl.DateTimeFormat("ru-RU", {
  day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", timeZoneName: "short",
});
export const zone = clock.resolvedOptions().timeZone;
export function localTime(iso: string) {
  const ms = Date.parse(iso);
  return Number.isFinite(ms) ? clock.format(ms) : "Время неизвестно";
}
