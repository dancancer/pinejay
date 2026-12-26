export const rawlabLimit = 500;

export function rawlabLink(library: string, photos: number[]): string | null {
  if (!/^[0-9a-f]{32}$/.test(library) || !photos.length || photos.length > rawlabLimit) return null;
  if (photos.some(id => !Number.isSafeInteger(id) || id <= 0)) return null;
  return `rawlab://pinejay/open?library=${library}&photos=${[...new Set(photos)].join(",")}`;
}

export function canOpenRawlab(device: Pick<Navigator, "platform" | "maxTouchPoints">): boolean {
  return device.platform === "MacIntel" && device.maxTouchPoints < 2;
}
