import { expect, test } from "vitest";
import { fingerprint } from "./fingerprint";
import samples from "./fingerprint.samples.json";

// server/tests/test_uploads.py 用同一份样本，两边算得一样，“库里已有”才查得到
test.each(samples as [number, string][])("%i 字节的文件和服务端算出同一个指纹", async (size, expected) => {
  const data = Uint8Array.from({ length: size }, (_, i) => (i * 31 + (i >> 8) * 7) & 255);
  expect(await fingerprint(new Blob([data]))).toBe(expected);
});
