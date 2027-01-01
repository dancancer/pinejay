import { blake2b } from "@noble/hashes/blake2.js";

const SEGMENT = 64 * 1024, WHOLE = 4 * SEGMENT;

/** 和服务端 content.py 的 fingerprint 算法一致，改一边要同时改另一边。局域网是 http，浏览器不给用 crypto.subtle，所以用库来算。 */
export async function fingerprint(file: Blob): Promise<string> {
  const { size } = file, h = blake2b.create({ dkLen: 16 });
  h.update(new TextEncoder().encode(`${size}:`));
  const add = async (from: number, to: number) => { h.update(new Uint8Array(await file.slice(from, to).arrayBuffer())); };
  if (size <= WHOLE) await add(0, size);
  else for (const at of [0, Math.floor((size - SEGMENT) / 2), size - SEGMENT]) await add(at, at + SEGMENT);
  return Array.from(h.digest(), b => b.toString(16).padStart(2, "0")).join("");
}
