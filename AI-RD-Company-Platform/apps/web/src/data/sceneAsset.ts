// 场景资源装载与校验。
//
// 03b「资产命名与发布」：地图资源包独立发布并带独立哈希；前端启动时校验哈希，
// 不匹配时降级到纯列表视图并告警，不阻塞系统使用（验收 V10）。
//
// 因此本模块不抛错给界面，而是返回可判定的装载结果。

import sceneLayoutRaw from "../data/sceneLayout.json";
import sceneManifestRaw from "../data/sceneManifest.json";
import type { Floor, SceneLayout } from "../visual/types";

export interface SceneAsset {
  layout: SceneLayout;
  scene_version: string;
  /** 布局文件实际摘要。 */
  actual_sha256: string;
  /** 清单登记摘要。 */
  expected_sha256: string;
  /** 哈希一致为 true。 */
  matched: boolean;
  /** 降级到纯列表视图为 true。 */
  degraded: boolean;
}

const encoder = new TextEncoder();

/**
 * SHA-256（纯实现）。
 *
 * 不使用 crypto.subtle：资源包校验在应用启动路径上必须同步可用，且测试环境
 * （jsdom）不保证提供 WebCrypto。实现按 FIPS 180-4，输出小写十六进制。
 */
export function sha256Hex(text: string): string {
  const bytes = encoder.encode(text);
  const bitLen = bytes.length * 8;
  // 填充：0x80 + 零字节 + 8 字节长度，总长为 64 的整数倍。
  const blocks = Math.ceil((bytes.length + 9) / 64);
  const total = blocks * 64;
  const withLen = new Uint8Array(total);
  withLen.set(bytes);
  withLen[bytes.length] = 0x80;
  const view = new DataView(withLen.buffer);
  view.setUint32(total - 4, bitLen >>> 0, false);
  view.setUint32(total - 8, Math.floor(bitLen / 0x100000000), false);

  const h = new Uint32Array([
    0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
    0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
  ]);
  const k = SHA256_K;

  // 位运算结果须显式转无符号，否则高位为 1 时会得到负数。
  const rotr = (x: number, n: number): number =>
    ((x >>> n) | (x << (32 - n))) >>> 0;

  for (let off = 0; off < total; off += 64) {
    const w = new Uint32Array(64);
    for (let i = 0; i < 16; i += 1) {
      w[i] = view.getUint32(off + i * 4, false);
    }
    for (let i = 16; i < 64; i += 1) {
      const x = w[i - 15]!;
      const y = w[i - 2]!;
      const s0 = (rotr(x, 7) ^ rotr(x, 18) ^ (x >>> 3)) >>> 0;
      const s1 = (rotr(y, 17) ^ rotr(y, 19) ^ (y >>> 10)) >>> 0;
      w[i] = (w[i - 16]! + s0 + w[i - 7]! + s1) >>> 0;
    }
    let a = h[0]!;
    let b = h[1]!;
    let c = h[2]!;
    let d = h[3]!;
    let e = h[4]!;
    let f = h[5]!;
    let g = h[6]!;
    let hh = h[7]!;
    for (let i = 0; i < 64; i += 1) {
      const S1 = (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) >>> 0;
      const ch = ((e & f) ^ (~e & g)) >>> 0;
      const t1 = (hh + S1 + ch + k[i]! + w[i]!) >>> 0;
      const S0 = (rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) >>> 0;
      const maj = ((a & b) ^ (a & c) ^ (b & c)) >>> 0;
      const t2 = (S0 + maj) >>> 0;
      hh = g;
      g = f;
      f = e;
      e = (d + t1) >>> 0;
      d = c;
      c = b;
      b = a;
      a = (t1 + t2) >>> 0;
    }
    h[0] = (h[0]! + a) >>> 0;
    h[1] = (h[1]! + b) >>> 0;
    h[2] = (h[2]! + c) >>> 0;
    h[3] = (h[3]! + d) >>> 0;
    h[4] = (h[4]! + e) >>> 0;
    h[5] = (h[5]! + f) >>> 0;
    h[6] = (h[6]! + g) >>> 0;
    h[7] = (h[7]! + hh) >>> 0;
  }

  let out = "";
  for (let i = 0; i < 8; i += 1) {
    out += h[i]!.toString(16).padStart(8, "0");
  }
  return out;
}

/** FIPS 180-4 轮常量（前 64 个素数立方根的小数部分）。 */
const SHA256_K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5,
  0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3,
  0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc,
  0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
  0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13,
  0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3,
  0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5,
  0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208,
  0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);

const MANIFEST = sceneManifestRaw as {
  scene_version: string;
  layout_file: string;
  sha256: string;
};

const LAYOUT_TEXT = JSON.stringify(sceneLayoutRaw);

/**
 * 装载并校验场景资源。
 *
 * 哈希不一致时降级到纯列表视图 —— 地图仍按布局渲染，但界面明确提示资源包
 * 校验失败并强制列表视图优先，业务功能不被阻塞。
 */
export function loadSceneAsset(): SceneAsset {
  const actual = sha256Hex(LAYOUT_TEXT);
  const matched = actual === MANIFEST.sha256;
  const layout = JSON.parse(LAYOUT_TEXT) as SceneLayout;
  return {
    layout,
    scene_version: MANIFEST.scene_version,
    actual_sha256: actual,
    expected_sha256: MANIFEST.sha256,
    matched,
    degraded: !matched,
  };
}

/** 按标识取楼层。 */
export function findFloor(
  layout: SceneLayout,
  floorId: string,
): Floor | undefined {
  return layout.floors.find((f) => f.floor_id === floorId);
}

/** 楼层内取房间。 */
export function findRoom(
  floor: Floor | undefined,
  roomId: string,
): Floor["rooms"][number] | undefined {
  return floor?.rooms.find((r) => r.room_id === roomId);
}
