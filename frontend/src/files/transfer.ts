export const CHUNK = 512 * 1024;
export const MAX_SIZE = 15 * 1024 * 1024;
export const ACCEPT = ".jpg,.jpeg,.png,.webp,.heic,.heif,.txt,.pdf";
export const date = new Intl.DateTimeFormat("ru-RU", {
  day: "numeric",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});

export function sizeLabel(size: number) {
  if (size < 1024) return size + " Б";
  return size < 1048576
    ? Math.ceil(size / 1024) + " КБ"
    : (size / 1048576).toLocaleString("ru-RU", { maximumFractionDigits: 2 }) +
        " МБ";
}

export async function digest(buffer: ArrayBuffer) {
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", buffer));
  return Array.from(hash, (n) => n.toString(16).padStart(2, "0")).join("");
}

export function encode(bytes: Uint8Array) {
  let binary = "";
  for (let i = 0; i < bytes.length; i += 8192)
    binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
  return btoa(binary);
}
