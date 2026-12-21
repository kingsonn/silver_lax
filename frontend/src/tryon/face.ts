import type { CatalogItem } from "./catalog";

/**
 * Try-on fitting in a 3D head coordinate system.
 *
 * MediaPipe's 468 landmarks are a real 3D point cloud in camera space: x and y
 * are image pixels and z is depth on the same scale as x. We align Google's
 * canonical face model (centimetres) to that cloud with a weighted rigid
 * similarity fit (Horn's quaternion method). The resulting rotation is a true
 * head pose, so the glasses rig - front plane, hinges, temple arms and ear
 * hooks - rotates with the face instead of being a flat image tracked in 2D.
 */

export type Pt = { x: number; y: number };
export type Landmark = { x: number; y: number; z?: number };
export type Vec3 = { x: number; y: number; z: number };

/** Rigid head pose: canonical cm -> camera pixels (pinhole perspective). */
export type Pose = {
  /** 3x3 row-major rotation, canonical camera axes (x right, y down, z away) -> camera axes */
  R: number[];
  /** pixels per centimetre at the canonical head origin */
  s: number;
  /** image position of the canonical head origin */
  tx: number;
  ty: number;
  /** camera distance from the head origin, in centimetres */
  D: number;
  /** camera-space depth of the fitted face centre, where perspective scale is 1 */
  zRef: number;
};

export type Placement = {
  pose: Pose;
  /** face oval outline in source pixels (the head silhouette used for occlusion) */
  face: Pt[];
};

/** Eyeglass prescription in diopters. Axis is in degrees (0-180). */
export type Rx = { sph: number; cyl: number; axis: number };
export const PLANO: Rx = { sph: 0, cyl: 0, axis: 0 };

/** One lens opening in the frame PNG, as fractions of the image width/height. */
export type LensRegion = { cx: number; cy: number; rx: number; ry: number };

type Tri = [number, number, number];

/** Canonical face model vertices in cm (x = wearer's left, y = up, z = toward camera). */
const CANON: Record<number, Tri> = {
  33: [-4.45, 2.66, 3.17],
  130: [-4.67, 2.66, 3.08],
  133: [-1.86, 2.59, 3.76],
  362: [1.86, 2.59, 3.76],
  263: [4.45, 2.66, 3.17],
  359: [4.67, 2.66, 3.08],
  168: [0, 3.27, 5.24],
  6: [0, 2.47, 5.79],
  5: [0, 0.37, 7.24],
  4: [0, -0.46, 7.59],
  1: [0, -1.13, 7.48],
  94: [0, -1.72, 6.6],
  19: [0, -1.5, 7.11],
  234: [-7.66, 0.67, -2.44],
  454: [7.66, 0.67, -2.44],
  127: [-7.74, 2.36, -2.01],
  356: [7.74, 2.36, -2.01],
  93: [-7.54, -1.05, -2.43],
  323: [7.54, -1.05, -2.43],
  132: [-7.27, -2.89, -2.25],
  361: [7.27, -2.89, -2.25],
  58: [-6.72, -4.79, -1.75],
  288: [6.72, -4.79, -1.75],
  172: [-5.94, -6.22, -0.63],
  397: [5.94, -6.22, -0.63],
  10: [0, 8.26, 4.48],
  21: [-7.09, 5.43, 0.1],
  251: [7.09, 5.43, 0.1],
  105: [-3.99, 5.11, 4.47],
  334: [3.99, 5.11, 4.47],
  70: [-5.72, 4.25, 2.83],
  300: [5.72, 4.25, 2.83],
  63: [-4.99, 4.8, 3.75],
  293: [4.99, 4.8, 3.75],
  152: [0, -9.4, 4.26],
  199: [0, -7.94, 5.18],
  136: [-5.09, -7.18, 0.71],
  365: [5.09, -7.18, 0.71],
  150: [-4.07, -7.99, 1.93],
  379: [4.07, -7.99, 1.93],
  206: [-2.96, -2.27, 4.44],
  426: [2.96, -2.27, 4.44],
  212: [-3.75, -4.5, 3.73],
  432: [3.75, -4.5, 3.73],
};

/** Face oval ring, in order around the face, for the head silhouette polygon. */
const FACE_OVAL = [
  10, 338, 297, 332, 284, 251, 389, 356, 454, 323, 361, 288, 397, 365, 379, 378,
  400, 377, 152, 148, 176, 149, 150, 136, 172, 58, 132, 93, 234, 127, 162, 21,
  54, 103, 67, 109,
];

type Corr = { id: number; X: [number, number, number]; Y: [number, number, number]; w: number };

/**
 * Landmarks on the lips, chin and jaw move with expression; down-weight them so
 * a smile does not rotate the whole head pose.
 */
function fitWeight(id: number): number {
  if (id === 1 || id === 4 || id === 94 || id === 19 || id === 152 || id === 199 || id === 136 || id === 365 || id === 150 || id === 379) return 0.35;
  if (id === 206 || id === 426 || id === 212 || id === 432 || id === 172 || id === 397 || id === 58 || id === 288 || id === 132 || id === 361) return 0.6;
  return 1;
}

/** Cyclic Jacobi eigen-decomposition of a symmetric 4x4 matrix. Vectors are columns. */
function jacobiEigen4(A0: number[][]): { values: number[]; vectors: number[][] } {
  const A = A0.map((r) => [...r]);
  const V: number[][] = [0, 1, 2, 3].map((i) => [0, 1, 2, 3].map((j) => (i === j ? 1 : 0)));
  for (let sweep = 0; sweep < 40; sweep++) {
    let off = 0;
    for (let p = 0; p < 4; p++) for (let q = p + 1; q < 4; q++) off += A[p][q] * A[p][q];
    if (off < 1e-18) break;
    for (let p = 0; p < 4; p++) {
      for (let q = p + 1; q < 4; q++) {
        const apq = A[p][q];
        if (Math.abs(apq) < 1e-15) continue;
        const theta = (A[q][q] - A[p][p]) / (2 * apq);
        const t = (theta >= 0 ? 1 : -1) / (Math.abs(theta) + Math.sqrt(theta * theta + 1));
        const c = 1 / Math.sqrt(t * t + 1);
        const sn = t * c;
        for (let k = 0; k < 4; k++) {
          const akp = A[k][p], akq = A[k][q];
          A[k][p] = c * akp - sn * akq;
          A[k][q] = sn * akp + c * akq;
        }
        for (let k = 0; k < 4; k++) {
          const apk = A[p][k], aqk = A[q][k];
          A[p][k] = c * apk - sn * aqk;
          A[q][k] = sn * apk + c * aqk;
        }
        for (let k = 0; k < 4; k++) {
          const vkp = V[k][p], vkq = V[k][q];
          V[k][p] = c * vkp - sn * vkq;
          V[k][q] = sn * vkp + c * vkq;
        }
      }
    }
  }
  return { values: [0, 1, 2, 3].map((i) => A[i][i]), vectors: V };
}

/** Weighted rigid similarity fit (rotation + uniform scale + translation) via Horn's method. */
function fitSimilarity(corr: Corr[]): Pose {
  let wsum = 0, x0 = 0, y0 = 0, z0 = 0, X0 = 0, Y0 = 0, Z0 = 0;
  for (const c of corr) {
    wsum += c.w;
    x0 += c.X[0] * c.w; y0 += c.X[1] * c.w; z0 += c.X[2] * c.w;
    X0 += c.Y[0] * c.w; Y0 += c.Y[1] * c.w; Z0 += c.Y[2] * c.w;
  }
  x0 /= wsum; y0 /= wsum; z0 /= wsum;
  X0 /= wsum; Y0 /= wsum; Z0 /= wsum;

  let Sxx = 0, Sxy = 0, Sxz = 0, Syx = 0, Syy = 0, Syz = 0, Szx = 0, Szy = 0, Szz = 0;
  for (const c of corr) {
    const ax = c.X[0] - x0, ay = c.X[1] - y0, az = c.X[2] - z0;
    const bx = c.Y[0] - X0, by = c.Y[1] - Y0, bz = c.Y[2] - Z0;
    Sxx += c.w * ax * bx; Sxy += c.w * ax * by; Sxz += c.w * ax * bz;
    Syx += c.w * ay * bx; Syy += c.w * ay * by; Syz += c.w * ay * bz;
    Szx += c.w * az * bx; Szy += c.w * az * by; Szz += c.w * az * bz;
  }
  const N = [
    [Sxx + Syy + Szz, Syz - Szy, Szx - Sxz, Sxy - Syx],
    [Syz - Szy, Sxx - Syy - Szz, Sxy + Syx, Szx + Sxz],
    [Szx - Sxz, Sxy + Syx, -Sxx + Syy - Szz, Syz + Szy],
    [Sxy - Syx, Szx + Sxz, Syz + Szy, -Sxx - Syy + Szz],
  ];
  const { values, vectors } = jacobiEigen4(N);
  let best = 0;
  for (let i = 1; i < 4; i++) if (values[i] > values[best]) best = i;
  const qw = vectors[0][best], qx = vectors[1][best], qy = vectors[2][best], qz = vectors[3][best];

  const R = [
    1 - 2 * (qy * qy + qz * qz), 2 * (qx * qy - qw * qz), 2 * (qx * qz + qw * qy),
    2 * (qx * qy + qw * qz), 1 - 2 * (qx * qx + qz * qz), 2 * (qy * qz - qw * qx),
    2 * (qx * qz - qw * qy), 2 * (qy * qz + qw * qx), 1 - 2 * (qx * qx + qy * qy),
  ];

  let dot = 0, norm = 0;
  for (const c of corr) {
    const ax = c.X[0] - x0, ay = c.X[1] - y0, az = c.X[2] - z0;
    const rx = R[0] * ax + R[1] * ay + R[2] * az;
    const ry = R[3] * ax + R[4] * ay + R[5] * az;
    const rz = R[6] * ax + R[7] * ay + R[8] * az;
    dot += c.w * (rx * (c.Y[0] - X0) + ry * (c.Y[1] - Y0) + rz * (c.Y[2] - Z0));
    norm += c.w * (ax * ax + ay * ay + az * az);
  }
  const s = Math.max(1e-6, dot / Math.max(1e-9, norm));
  const tx = X0 - s * (R[0] * x0 + R[1] * y0 + R[2] * z0);
  const ty = Y0 - s * (R[3] * x0 + R[4] * y0 + R[5] * z0);
  return { R, s, tx, ty, D: 1e6, zRef: 0 };
}

/** Typical selfie camera focal length as a fraction of the longer image side. */
const FOCAL_FACTOR = 1.05;

/**
 * Re-fit the scale under pinhole perspective. Horn's fit gives the rotation and
 * a weak-perspective scale; because the frame front sits ~6 cm in front of the
 * head centre, a flat projection makes it shrink on a turned or close-up face.
 * The camera distance follows from the focal length, and the scale is solved so
 * the face landmarks still land where MediaPipe found them under that same lens.
 */
function fitPerspective(pose: Pose, corr: Corr[], srcW: number, srcH: number): Pose {
  const focal = FOCAL_FACTOR * Math.max(srcW, srcH);
  const R = pose.R;
  let wsum = 0, X0 = 0, Y0 = 0, x0 = 0, y0 = 0, z0 = 0;
  for (const c of corr) {
    wsum += c.w;
    X0 += c.Y[0] * c.w; Y0 += c.Y[1] * c.w;
    x0 += c.X[0] * c.w; y0 += c.X[1] * c.w; z0 += c.X[2] * c.w;
  }
  X0 /= wsum; Y0 /= wsum;
  x0 /= wsum; y0 /= wsum; z0 /= wsum;

  let s = pose.s;
  for (let iter = 0; iter < 8; iter++) {
    let num = 0, den = 0;
    for (const c of corr) {
      const ax = c.X[0] - x0, ay = c.X[1] - y0, az = c.X[2] - z0;
      const rx = R[0] * ax + R[1] * ay + R[2] * az;
      const ry = R[3] * ax + R[4] * ay + R[5] * az;
      const rz = R[6] * ax + R[7] * ay + R[8] * az;
      const k = focal / Math.max(focal * 0.3, focal + s * rz);
      const dx = c.Y[0] - X0, dy = c.Y[1] - Y0;
      num += c.w * k * (rx * dx + ry * dy);
      den += c.w * k * k * (rx * rx + ry * ry);
    }
    if (den > 1e-9) s = clamp(num / den, pose.s * 0.55, pose.s * 1.15);
  }
  const rx0 = R[0] * x0 + R[1] * y0 + R[2] * z0;
  const ry0 = R[3] * x0 + R[4] * y0 + R[5] * z0;
  const rz0 = R[6] * x0 + R[7] * y0 + R[8] * z0;
  const k0 = focal / (focal + s * rz0);
  // MediaPipe's depth is compressed relative to x/y, so the similarity scale
  // lands a few percent below a real frame of known size on the same face.
  s *= 1.08;
  // Perspective is calibrated on the glasses plane, not the face centroid: the
  // two front lenses then diverge symmetrically as the head turns, while the
  // overall frame size stays fixed.
  return { ...pose, s, tx: X0 - s * k0 * rx0, ty: Y0 - s * k0 * ry0, D: focal / s, zRef: -R[8] * FRONT_Z };
}

function poseResidual(pose: Pose, c: Corr): number {
  const R = pose.R;
  const px = pose.tx + pose.s * (R[0] * c.X[0] + R[1] * c.X[1] + R[2] * c.X[2]);
  const py = pose.ty + pose.s * (R[3] * c.X[0] + R[4] * c.X[1] + R[5] * c.X[2]);
  const pz = pose.s * (R[6] * c.X[0] + R[7] * c.X[1] + R[8] * c.X[2]);
  return Math.hypot(px - c.Y[0], py - c.Y[1], pz - c.Y[2]);
}

export function placementFrom(landmarks: Landmark[], srcW: number, srcH: number): Placement {
  const corr: Corr[] = [];
  for (const key in CANON) {
    const id = +key;
    const lm = landmarks[id];
    if (!lm) continue;
    const c = CANON[id];
    corr.push({
      id,
      // canonical y is up and z is toward the camera; MediaPipe y is down and
      // z positive away, so flip both when matching the camera cloud
      X: [c[0], -c[1], -c[2]],
      Y: [lm.x * srcW, lm.y * srcH, (lm.z ?? 0) * srcW],
      w: fitWeight(id),
    });
  }
  let pose = fitSimilarity(corr);
  // refit once without landmarks that disagree strongly (hair, hand, squint)
  const res = corr.map((c) => poseResidual(pose, c));
  const sorted = [...res].sort((a, b) => a - b);
  const med = sorted[sorted.length >> 1] || 1;
  const keep = corr.filter((_, i) => res[i] <= Math.max(med * 2.5, pose.s * 0.8));
  if (keep.length >= 14 && keep.length < corr.length) pose = fitSimilarity(keep);
  pose = fitPerspective(pose, keep.length >= 14 ? keep : corr, srcW, srcH);
  const face = FACE_OVAL.map((i) => ({ x: landmarks[i].x * srcW, y: landmarks[i].y * srcH }));
  return { pose, face };
}

/** Project a canonical head-space point (cm) to source pixels, with camera perspective. */
export function project3(pose: Pose, p: Vec3): Pt {
  const R = pose.R, s = pose.s;
  const rx = R[0] * p.x - R[1] * p.y - R[2] * p.z;
  const ry = R[3] * p.x - R[4] * p.y - R[5] * p.z;
  // camera-space depth away from the viewer: points nearer the lens (frame front) grow
  const rz = R[6] * p.x - R[7] * p.y - R[8] * p.z;
  const k = (pose.D + pose.zRef) / Math.max(1, pose.D + rz);
  return { x: pose.tx + s * k * rx, y: pose.ty + s * k * ry };
}

/** Project a canonical direction vector (cm) to source pixels (local affine, at the head origin). */
function projectDir(pose: Pose, v: Vec3): Pt {
  const R = pose.R, s = pose.s;
  return {
    x: s * (R[0] * v.x - R[1] * v.y - R[2] * v.z),
    y: s * (R[3] * v.x - R[4] * v.y - R[5] * v.z),
  };
}

function matToQuat(R: number[]): [number, number, number, number] {
  const tr = R[0] + R[4] + R[8];
  let w: number, x: number, y: number, z: number;
  if (tr > 0) {
    const S = Math.sqrt(tr + 1) * 2;
    w = 0.25 * S; x = (R[7] - R[5]) / S; y = (R[2] - R[6]) / S; z = (R[3] - R[1]) / S;
  } else if (R[0] > R[4] && R[0] > R[8]) {
    const S = Math.sqrt(1 + R[0] - R[4] - R[8]) * 2;
    w = (R[7] - R[5]) / S; x = 0.25 * S; y = (R[1] + R[3]) / S; z = (R[2] + R[6]) / S;
  } else if (R[4] > R[8]) {
    const S = Math.sqrt(1 + R[4] - R[0] - R[8]) * 2;
    w = (R[2] - R[6]) / S; x = (R[1] + R[3]) / S; y = 0.25 * S; z = (R[5] + R[7]) / S;
  } else {
    const S = Math.sqrt(1 + R[8] - R[0] - R[4]) * 2;
    w = (R[3] - R[1]) / S; x = (R[2] + R[6]) / S; y = (R[5] + R[7]) / S; z = 0.25 * S;
  }
  const n = Math.hypot(w, x, y, z) || 1;
  return [w / n, x / n, y / n, z / n];
}

function quatToMat(q: [number, number, number, number]): number[] {
  const [w, x, y, z] = q;
  return [
    1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y),
    2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x),
    2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y),
  ];
}

/** Exponential smoothing state for the head fit (slerp for rotation). */
export class Smoother {
  private cur: Placement | null = null;
  constructor(private a = 0.4) {}

  reset() {
    this.cur = null;
  }

  next(target: Placement): Placement {
    if (!this.cur) {
      this.cur = {
        pose: { R: [...target.pose.R], s: target.pose.s, tx: target.pose.tx, ty: target.pose.ty, D: target.pose.D, zRef: target.pose.zRef },
        face: target.face,
      };
      return this.cur;
    }
    const a = this.a;
    const qa = matToQuat(this.cur.pose.R);
    let qb = matToQuat(target.pose.R);
    let dot = qa[0] * qb[0] + qa[1] * qb[1] + qa[2] * qb[2] + qa[3] * qb[3];
    if (dot < 0) {
      qb = [-qb[0], -qb[1], -qb[2], -qb[3]];
      dot = -dot;
    }
    let q: [number, number, number, number];
    if (dot > 0.9995) {
      q = [
        qa[0] + (qb[0] - qa[0]) * a,
        qa[1] + (qb[1] - qa[1]) * a,
        qa[2] + (qb[2] - qa[2]) * a,
        qa[3] + (qb[3] - qa[3]) * a,
      ];
    } else {
      const th = Math.acos(Math.min(1, Math.max(-1, dot)));
      const sth = Math.sin(th);
      const wa = Math.sin((1 - a) * th) / sth;
      const wb = Math.sin(a * th) / sth;
      q = [
        qa[0] * wa + qb[0] * wb,
        qa[1] * wa + qb[1] * wb,
        qa[2] * wa + qb[2] * wb,
        qa[3] * wa + qb[3] * wb,
      ];
    }
    const n = Math.hypot(q[0], q[1], q[2], q[3]) || 1;
    this.cur.pose.R = quatToMat([q[0] / n, q[1] / n, q[2] / n, q[3] / n]);
    this.cur.pose.s += (target.pose.s - this.cur.pose.s) * a;
    this.cur.pose.tx += (target.pose.tx - this.cur.pose.tx) * a;
    this.cur.pose.ty += (target.pose.ty - this.cur.pose.ty) * a;
    this.cur.pose.D += (target.pose.D - this.cur.pose.D) * a;
    this.cur.pose.zRef += (target.pose.zRef - this.cur.pose.zRef) * a;
    this.cur.face = target.face;
    return this.cur;
  }
}

const lensCache = new WeakMap<HTMLImageElement, LensRegion[]>();

/**
 * Find the two transparent openings (lenses) in a frame cutout.
 * Flood-fills from the image border to separate the exterior from enclosed holes,
 * so tinted lens areas (semi-transparent) still count as openings.
 */
export function detectLenses(img: HTMLImageElement): LensRegion[] {
  const cached = lensCache.get(img);
  if (cached) return cached;

  const w = img.naturalWidth;
  const h = img.naturalHeight;
  if (!w || !h) return [];

  const c = document.createElement("canvas");
  c.width = w;
  c.height = h;
  const ctx = c.getContext("2d", { willReadFrequently: true });
  if (!ctx) return [];
  ctx.drawImage(img, 0, 0);
  const data = ctx.getImageData(0, 0, w, h).data;

  const n = w * h;
  const alpha = (i: number) => data[i * 4 + 3];

  // Exterior = fully transparent pixels (alpha 0) connected to the image border.
  // Tinted openings (0 < alpha < 128) stay candidate lens area even when their
  // rim is only partly drawn; fully transparent enclosed holes count as well.
  const ext = new Uint8Array(n);
  const stack: number[] = [];
  const pushExt = (i: number) => {
    if (alpha(i) === 0 && !ext[i]) {
      ext[i] = 1;
      stack.push(i);
    }
  };
  for (let x = 0; x < w; x++) {
    pushExt(x);
    pushExt((h - 1) * w + x);
  }
  for (let y = 0; y < h; y++) {
    pushExt(y * w);
    pushExt(y * w + w - 1);
  }
  while (stack.length) {
    const i = stack.pop()!;
    const x = i % w;
    const y = (i - x) / w;
    if (x > 0 && alpha(i - 1) === 0 && !ext[i - 1]) {
      ext[i - 1] = 1;
      stack.push(i - 1);
    }
    if (x < w - 1 && alpha(i + 1) === 0 && !ext[i + 1]) {
      ext[i + 1] = 1;
      stack.push(i + 1);
    }
    if (y > 0 && alpha(i - w) === 0 && !ext[i - w]) {
      ext[i - w] = 1;
      stack.push(i - w);
    }
    if (y < h - 1 && alpha(i + w) === 0 && !ext[i + w]) {
      ext[i + w] = 1;
      stack.push(i + w);
    }
  }

  const isLens = (i: number) => alpha(i) < 128 && !ext[i];
  const seen = new Uint8Array(n);
  const minArea = n * 0.008;

  const measure = (starts: number[], accept: (i: number) => boolean) => {
    let area = 0;
    let minX = w;
    let maxX = 0;
    let minY = h;
    let maxY = 0;
    let sumX = 0;
    while (starts.length) {
      const i = starts.pop()!;
      const x = i % w;
      const y = (i - x) / w;
      area++;
      sumX += x;
      if (x < minX) minX = x;
      if (x > maxX) maxX = x;
      if (y < minY) minY = y;
      if (y > maxY) maxY = y;
      const nb = [x > 0 ? i - 1 : -1, x < w - 1 ? i + 1 : -1, y > 0 ? i - w : -1, y < h - 1 ? i + w : -1];
      for (const j of nb) {
        if (j >= 0 && accept(j) && !seen[j]) {
          seen[j] = 1;
          starts.push(j);
        }
      }
    }
    const box = (x0: number, x1: number) => ({
      cx: (x0 + x1 + 1) / 2 / w,
      cy: (minY + maxY + 1) / 2 / h,
      rx: (x1 - x0 + 1) / 2 / w,
      ry: (maxY - minY + 1) / 2 / h,
    });
    return { area, minX, maxX, sumX, box };
  };

  const regions: { area: number; lens: LensRegion; split?: LensRegion[] }[] = [];
  for (let start = 0; start < n; start++) {
    if (!isLens(start) || seen[start]) continue;
    seen[start] = 1;
    const r = measure([start], isLens);
    if (r.area < minArea) continue;
    const single = r.box(r.minX, r.maxX);
    if (single.rx > 0.34) {
      // both lenses merged into one region (a single opening is never this wide): split around the horizontal middle
      const mid = Math.round(r.sumX / r.area);
      for (let i = 0; i < n; i++) seen[i] = 0;
      const left: number[] = [];
      const right: number[] = [];
      for (let y = 0; y < h; y++) {
        for (let x = r.minX; x <= r.maxX; x++) {
          const i = y * w + x;
          if (isLens(i)) {
            seen[i] = 1;
            if (x < mid) left.push(i);
            else right.push(i);
          }
        }
      }
      const split = [left, right]
        .filter((s) => s.length >= minArea)
        .map((s) => {
          const m = measure(s, () => false);
          return m.box(m.minX, m.maxX);
        });
      if (split.length === 2) {
        regions.push({ area: r.area, lens: single, split });
        continue;
      }
    }
    regions.push({ area: r.area, lens: single });
  }
  regions.sort((a, b) => b.area - a.area);
  const top = regions[0];
  const out = top?.split ?? regions.slice(0, 2).map((r) => r.lens);
  lensCache.set(img, out);
  return out;
}

export function isPlano(rx: Rx): boolean {
  return Math.abs(rx.sph) < 0.01 && Math.abs(rx.cyl) < 0.01;
}

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));

/**
 * Approximate spectacle magnification per meridian.
 * Minus lenses minify and plus lenses magnify the face behind them.
 * Uses the thin-lens rule of thumb 1 / (1 - d·F) at a ~18 mm vertex distance.
 */
export function lensPowers(rx: Rx): { alongAxis: number; acrossAxis: number } {
  const d = 0.018;
  const mag = (F: number) => clamp(1 / (1 - d * F), 0.75, 1.22);
  return { alongAxis: mag(rx.sph), acrossAxis: mag(rx.sph + rx.cyl) };
}

/**
 * Prescription lens effect. Called with the frame-front transform active, so lens
 * ellipses are given in PNG pixels; the scene behind is drawn in source pixels
 * with magnification and cylinder smear centred on each lens.
 */
function drawRxLenses(
  ctx: CanvasRenderingContext2D,
  base: DOMMatrix,
  source: CanvasImageSource,
  lenses: { cx: number; cy: number; rx: number; ry: number }[],
  rx: Rx,
  cmPerPx: number,
  srcPxPerCm: number,
  srcW: number,
  srcH: number
) {
  const { alongAxis, acrossAxis } = lensPowers(rx);
  const axis = (rx.axis * Math.PI) / 180;
  // cylinder smears the image perpendicular to the cylinder axis
  const smearDir = axis + Math.PI / 2;
  const frameCm = (lenses[0] ? Math.abs(lenses[1].cx - lenses[0].cx) / cmPerPx : 7) * 2;
  const smear = clamp(Math.abs(rx.cyl) * 0.011, 0, 0.12) * frameCm * srcPxPerCm;
  const soft =
    Math.abs(rx.sph) > 4.5
      ? clamp((Math.abs(rx.sph) - 4.5) * 0.0025, 0, 0.02) * frameCm * srcPxPerCm
      : 0;
  const passes = clamp(Math.round(smear) + 1, 1, 9);

  for (const lens of lenses) {
    // device position of the lens centre (current transform = base · frame front)
    const dev = ctx.getTransform().transformPoint(new DOMPoint(lens.cx, lens.cy));

    ctx.save();
    ctx.beginPath();
    ctx.ellipse(lens.cx, lens.cy, lens.rx, lens.ry, 0, 0, Math.PI * 2);
    ctx.clip();

    // back to source-pixel space; the clip stays put in device space
    ctx.setTransform(base);
    const c = base.inverse().transformPoint(dev);

    // draw the scene seen through the lens, magnified per meridian
    const drawPass = (ox: number, oy: number, alpha: number) => {
      ctx.save();
      ctx.globalAlpha = alpha;
      ctx.translate(c.x + ox, c.y + oy);
      ctx.rotate(axis);
      ctx.scale(alongAxis, acrossAxis);
      ctx.rotate(-axis);
      ctx.translate(-c.x, -c.y);
      ctx.drawImage(source, 0, 0, srcW, srcH);
      ctx.restore();
    };

    const batch = passes + (smear > 0 ? 0 : 1);
    for (let i = 0; i < batch; i++) {
      const t = passes > 1 ? i / (passes - 1) - 0.5 : 0;
      drawPass(Math.cos(smearDir) * smear * t, Math.sin(smearDir) * smear * t, 1 / batch);
    }
    if (soft > 0) {
      for (let a = 0; a < 4; a++) {
        const ang = (a * Math.PI) / 2 + Math.PI / 4;
        drawPass(Math.cos(ang) * soft, Math.sin(ang) * soft, 0.25);
      }
    }

    // minus lenses look denser toward the edge
    if (rx.sph < -0.5) {
      const g = ctx.createRadialGradient(
        c.x,
        c.y,
        Math.min(lens.rx, lens.ry) * 0.7,
        c.x,
        c.y,
        Math.max(lens.rx, lens.ry) * 1.02
      );
      g.addColorStop(0, "rgba(12,10,22,0)");
      g.addColorStop(1, `rgba(12,10,22,${Math.min(0.4, Math.abs(rx.sph) * 0.04)})`);
      ctx.fillStyle = g;
      ctx.fillRect(c.x - lens.rx, c.y - lens.ry, lens.rx * 2, lens.ry * 2);
    }
    ctx.restore();
  }
}

function hexRgb(hex: string): [number, number, number] {
  const m = /^#?([0-9a-f]{6})$/i.exec((hex || "").trim());
  if (!m) return [60, 60, 66];
  const n = parseInt(m[1], 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function mixRgb(a: [number, number, number], b: [number, number, number], t: number): [number, number, number] {
  return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
}

function rgbCss(r: number, g: number, b: number, a = 1): string {
  return `rgba(${Math.round(r)},${Math.round(g)},${Math.round(b)},${a})`;
}

function cubicAt(p0: Pt, p1: Pt, p2: Pt, p3: Pt, t: number): Pt {
  const u = 1 - t;
  const a = u * u * u, b = 3 * u * u * t, c = 3 * u * t * t, d = t * t * t;
  return {
    x: a * p0.x + b * p1.x + c * p2.x + d * p3.x,
    y: a * p0.y + b * p1.y + c * p2.y + d * p3.y,
  };
}

/** seeded PRNG so tortoise mottling stays fixed to the product, not frame-to-frame */
function seeded(seed: number) {
  let s = seed >>> 0 || 1;
  return () => {
    s = (s * 1664525 + 1013904223) >>> 0;
    return s / 4294967296;
    };
}

/**
 * Where the glasses rig sits on the canonical head, in centimetres.
 * Canonical eye centres are (±3.15, 2.62, 3.47) → pupils 63 mm apart.
 *  - The frame front is a plane ~1.9 cm in front of the eye centres, with the
 *    lens optical centres on the pupils; the nose ridge sits in its bridge opening.
 *  - Temple hinges sit at the back edge of that plane.
 *  - Temple arms run back along the side of the head to the top of the ear and
 *    hook down behind it.
 */
const EYE_Y = 2.3;
/** Frame front plane sits just in front of the canonical nose bridge (z ~ 5.79). */
const FRONT_Z = 5.9;
/** Top of the ear where the temple arm rests, then the hook curves behind it. */
const EAR: Vec3 = { x: 7.85, y: 3.05, z: -2.9 };
const FRAME_PD_FALLBACK = 7.0;
const FRAME_WIDTH_FALLBACK = 13.6;

type Rig = {
  imgW: number;
  imgH: number;
  /** lens openings in PNG pixels, left then right */
  lenses: { cx: number; cy: number; rx: number; ry: number }[];
  /** midpoint between the lens centres in PNG pixels */
  mid: Pt;
  /** centimetres represented by one PNG pixel */
  cmPerPx: number;
  /** hinge points in canonical head space (cm) */
  hinges: [Vec3, Vec3];
};

const rigCache = new WeakMap<HTMLImageElement, Map<string, Rig>>();

/**
 * Physical size of the frame from the product's own dimensions: the renderers'
 * lens openings and the real lens width + bridge give centimetres per pixel, so
 * a 135 mm frame renders 135 mm wide in the 3D head space instead of being
 * stretched to the eye distance by an arbitrary fit factor.
 */
export function frameRig(item: CatalogItem, img: HTMLImageElement): Rig {
  let byItem = rigCache.get(img);
  if (!byItem) {
    byItem = new Map();
    rigCache.set(img, byItem);
  }
  const hit = byItem.get(item.id);
  if (hit) return hit;

  const imgW = img.naturalWidth || 1200;
  const imgH = img.naturalHeight || 600;
  const source = item.lenses && item.lenses.length >= 2 ? item.lenses : detectLenses(img);
  const lenses = [...source].sort((a, b) => a.cx - b.cx).slice(0, 2);
  const hingeFrac: [number, number][] =
    item.hinges && item.hinges.length >= 2 ? item.hinges : [[0.035, 0.45], [0.965, 0.45]];
  const frameWidthCm = item.frameWidthMm ? item.frameWidthMm / 10 : FRAME_WIDTH_FALLBACK;
  const hingeSpan = Math.max(0.2, (hingeFrac[1][0] - hingeFrac[0][0]) * imgW);

  let mid: Pt;
  let cmPerPx: number;
  if (lenses.length >= 2) {
    mid = {
      x: ((lenses[0].cx + lenses[1].cx) / 2) * imgW,
      y: ((lenses[0].cy + lenses[1].cy) / 2) * imgH,
    };
    // real frame PD (lens width + bridge, e.g. 50 + 20 = 70 mm) is the distance
    // between the two lens optical centres in the picture
    const framePd =
      item.lensWidthMm && item.bridgeMm ? (item.lensWidthMm + item.bridgeMm) / 10 : FRAME_PD_FALLBACK;
    cmPerPx = framePd / Math.max(0.05, (lenses[1].cx - lenses[0].cx) * imgW);
    if (!(cmPerPx * imgW > 9 && cmPerPx * imgW < 19)) cmPerPx = frameWidthCm / hingeSpan;
  } else {
    cmPerPx = frameWidthCm / hingeSpan;
    mid = { x: imgW * 0.5, y: imgH * 0.5 };
  }
  const toCanon = (hf: [number, number]): Vec3 => ({
    x: (hf[0] * imgW - mid.x) * cmPerPx,
    y: EYE_Y - (hf[1] * imgH - mid.y) * cmPerPx,
    z: FRONT_Z - 0.2,
  });
  const rig: Rig = {
    imgW,
    imgH,
    lenses: lenses.map((l) => ({ cx: l.cx * imgW, cy: l.cy * imgH, rx: l.rx * imgW, ry: l.ry * imgH })),
    mid,
    cmPerPx,
    hinges: [toCanon(hingeFrac[0]), toCanon(hingeFrac[1])],
  };
  byItem.set(item.id, rig);
  return rig;
}

function frontPoint(pose: Pose, rig: Rig, px: number, py: number): Pt {
  return project3(pose, {
    x: (px - rig.mid.x) * rig.cmPerPx,
    y: EYE_Y + (rig.mid.y - py) * rig.cmPerPx,
    z: FRONT_Z,
  });
}

/**
 * Local PNG-pixel -> source-pixel affine of the frame front plane at one point.
 * Sampling it across the width of the frame turns into a perspective-correct
 * trapezoid: the lens nearer the camera grows and the far one shrinks.
 */
function frontMatrix(
  pose: Pose,
  rig: Rig,
  px: number,
  py: number
): [number, number, number, number, number, number] {
  const p0 = frontPoint(pose, rig, px, py);
  const dx = frontPoint(pose, rig, px + 1, py);
  const dy = frontPoint(pose, rig, px, py + 1);
  const a = dx.x - p0.x, b = dx.y - p0.y;
  const c = dy.x - p0.x, d = dy.y - p0.y;
  return [a, b, c, d, p0.x - a * px - c * py, p0.y - b * px - d * py];
}

function bez3(p0: Vec3, p1: Vec3, p2: Vec3, p3: Vec3, t: number): Vec3 {
  const u = 1 - t;
  const a = u * u * u, b = 3 * u * u * t, c = 3 * u * t * t, d = t * t * t;
  return {
    x: a * p0.x + b * p1.x + c * p2.x + d * p3.x,
    y: a * p0.y + b * p1.y + c * p2.y + d * p3.y,
    z: a * p0.z + b * p1.z + c * p2.z + d * p3.z,
  };
}

/** 3D centreline of one temple arm: hinge -> top of the ear -> hook behind the ear. */
export function armPath(hinge: Vec3, side: -1 | 1): { p: Vec3; w: number }[] {
  const ear: Vec3 = { x: side * EAR.x, y: EAR.y, z: EAR.z };
  // run back along the side of the head, bowing outward past the temple so the
  // arm clears the cheek instead of cutting through it
  const sideX = side * 7.62;
  const p1: Vec3 = {
    x: Math.abs(hinge.x) < 7.62 ? sideX : hinge.x,
    y: hinge.y + (ear.y - hinge.y) * 0.33,
    z: hinge.z + (ear.z - hinge.z) * 0.33,
  };
  const p2: Vec3 = {
    x: sideX,
    y: hinge.y + (ear.y - hinge.y) * 0.67,
    z: hinge.z + (ear.z - hinge.z) * 0.67,
  };
  // ear hook: over the top of the ear and a short bend down behind the auricle,
  // ending at the upper ear instead of running down to the lobe
  const tip: Vec3 = { x: side * (EAR.x - 0.4), y: EAR.y - 1.6, z: EAR.z - 0.9 };
  const q1: Vec3 = { x: ear.x + side * 0.05, y: ear.y - 0.45, z: ear.z - 0.4 };
  const q2: Vec3 = { x: tip.x + side * 0.16, y: tip.y + 0.9, z: tip.z + 0.2 };
  const out: { p: Vec3; w: number }[] = [];
  for (let i = 0; i <= 12; i++) {
    const t = i / 12;
    out.push({ p: bez3(hinge, p1, p2, ear, t), w: 1 - 0.16 * t });
  }
  for (let i = 1; i <= 10; i++) {
    const t = i / 10;
    out.push({ p: bez3(ear, q1, q2, tip, t), w: 0.84 - 0.42 * t });
  }
  return out;
}

/**
 * Draw one temple arm projected from canonical space. Called with the context
 * clipped to outside the face silhouette, so the arm disappears behind the head.
 */
function drawTempleArm(
  ctx: CanvasRenderingContext2D,
  pose: Pose,
  arm: { p: Vec3; w: number }[],
  thickCm: number,
  spec: CatalogItem["temple"],
  seed: number
) {
  const pxPerCm = pose.s;
  const path = arm.map(({ p, w }) => ({ ...project3(pose, p), w }));
  type S = { x: number; y: number; hw: number; tx: number; ty: number };
  const pts: S[] = path.map((p, i) => {
    const a = path[Math.max(0, i - 1)];
    const b = path[Math.min(path.length - 1, i + 1)];
    let tx = b.x - a.x, ty = b.y - a.y;
    const len = Math.hypot(tx, ty) || 1;
    tx /= len;
    ty /= len;
    return { x: p.x, y: p.y, hw: (thickCm / 2) * p.w * pxPerCm, tx, ty };
  });

  // ribbon outline (both sides of the centreline) + rounded tip
  const left: Pt[] = [], right: Pt[] = [];
  for (const s of pts) {
    const nx = -s.ty, ny = s.tx;
    left.push({ x: s.x + nx * s.hw, y: s.y + ny * s.hw });
    right.push({ x: s.x - nx * s.hw, y: s.y - ny * s.hw });
  }
  const tipP = pts[pts.length - 1];
  const cap: Pt[] = [];
  const tipAng = Math.atan2(tipP.ty, tipP.tx);
  for (let i = 1; i < 6; i++) {
    const a = tipAng + Math.PI / 2 - (Math.PI * i) / 6;
    cap.push({ x: tipP.x + Math.cos(a) * tipP.hw, y: tipP.y + Math.sin(a) * tipP.hw });
  }
  const outline = () => {
    ctx.beginPath();
    ctx.moveTo(left[0].x, left[0].y);
    for (let i = 1; i < left.length; i++) ctx.lineTo(left[i].x, left[i].y);
    for (const c of cap) ctx.lineTo(c.x, c.y);
    for (let i = right.length - 1; i >= 0; i--) ctx.lineTo(right[i].x, right[i].y);
    ctx.closePath();
  };

  const hex = spec?.hex || "#3b3b40";
  const base = hexRgb(hex);
  const alpha = spec?.alpha ?? 1;
  const metal = spec?.metal ?? false;
  const white: [number, number, number] = [255, 255, 255];
  const black: [number, number, number] = [12, 10, 14];

  // gradient across the arm so it reads as a rounded solid, lit from above
  const mid = pts[Math.floor(pts.length * 0.35)];
  let nx = -mid.ty, ny = mid.tx;
  if (ny > 0) { nx = -nx; ny = -ny; }
  const grad = ctx.createLinearGradient(
    mid.x - nx * mid.hw * 2,
    mid.y - ny * mid.hw * 2,
    mid.x + nx * mid.hw * 2,
    mid.y + ny * mid.hw * 2
  );
  const light = rgbCss(...mixRgb(base, white, metal ? 0.62 : 0.24));
  const baseC = rgbCss(...base);
  const dark = rgbCss(...mixRgb(base, black, metal ? 0.5 : 0.4));
  if (metal) {
    grad.addColorStop(0, light);
    grad.addColorStop(0.28, baseC);
    grad.addColorStop(0.55, light);
    grad.addColorStop(0.8, baseC);
    grad.addColorStop(1, dark);
  } else {
    grad.addColorStop(0, light);
    grad.addColorStop(0.42, baseC);
    grad.addColorStop(1, dark);
  }

  ctx.globalAlpha = alpha;
  outline();
  ctx.fillStyle = grad;
  ctx.fill();

  // tortoise / demi acetate: mottled pattern clipped to the arm
  if (spec?.pattern === "tortoise") {
    ctx.save();
    ctx.clip();
    const rnd = seeded(seed);
    const thickPx = thickCm * pxPerCm;
    const darkSpot = mixRgb(base, [18, 10, 6], 0.62);
    const amberSpot = mixRgb(base, [206, 138, 58], 0.42);
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const p of pts) {
      minX = Math.min(minX, p.x); maxX = Math.max(maxX, p.x);
      minY = Math.min(minY, p.y); maxY = Math.max(maxY, p.y);
    }
    const spanX = maxX - minX || 1, spanY = maxY - minY || 1;
    for (let i = 0; i < 34; i++) {
      const px = minX + rnd() * spanX;
      const py = minY + rnd() * spanY;
      const r = thickPx * (0.35 + rnd() * 0.8);
      ctx.fillStyle = rgbCss(...(rnd() < 0.72 ? darkSpot : amberSpot), 0.82);
      ctx.beginPath();
      ctx.ellipse(px, py, r * (1.1 + rnd() * 0.7), r * (0.6 + rnd() * 0.4), rnd() * Math.PI, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }

  // gloss line along the top of the arm
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  ctx.beginPath();
  const gloss = pts.slice(0, pts.length - 2);
  for (let i = 0; i < gloss.length; i++) {
    const s = gloss[i];
    const o = s.hw * (metal ? 0.2 : 0.42);
    const px = s.x - s.ty * o;
    const py = s.y + s.tx * o;
    if (i === 0) ctx.moveTo(px, py);
    else ctx.lineTo(px, py);
  }
  ctx.strokeStyle = metal ? "rgba(255,255,255,0.78)" : "rgba(255,255,255,0.26)";
  ctx.lineWidth = Math.max(0.8, thickCm * pxPerCm * (metal ? 0.22 : 0.2));
  ctx.globalAlpha = Math.min(1, alpha + 0.15);
  ctx.stroke();

  // crisp edge so transparent acetate still reads against skin
  ctx.globalAlpha = Math.min(1, alpha + 0.28);
  outline();
  ctx.strokeStyle = rgbCss(...mixRgb(base, black, 0.55), 0.5);
  ctx.lineWidth = Math.max(1, thickCm * pxPerCm * 0.1);
  ctx.stroke();
  ctx.globalAlpha = 1;
}

/**
 * Draw the temple arm on the side of the head facing the camera. The straight run
 * lies on the visible temple skin; the ear hook goes behind the head and is
 * clipped to outside the face silhouette, so it emerges on its own with turn.
 * The far-side arm is behind the head and never drawn.
 */
/** Which side of the head faces the camera: +1 = canonical +x, -1 = canonical -x. */
export function nearSide(pose: Pose): -1 | 1 {
  return pose.R[6] <= 0 ? 1 : -1;
}

function drawTemples3D(
  ctx: CanvasRenderingContext2D,
  item: CatalogItem,
  pl: Placement,
  rig: Rig,
  srcW: number,
  srcH: number
) {
  const pose = pl.pose;
  // the side of the head whose +x axis points toward the camera is the near side
  const near = nearSide(pose);
  const thickCm = clamp((item.temple?.thicknessMm ?? 4.2) / 10, 0.22, 0.9);
  const seed = item.id.split("").reduce((a, c) => (a * 31 + c.charCodeAt(0)) >>> 0, 7);
  const full = armPath(rig.hinges[near === -1 ? 0 : 1], near);
  const run = full.slice(0, 13);
  const hook = full.slice(12);

  if (pl.face.length >= 3) {
    // the straight run lies on the visible temple skin, so keep it inside the
    // face silhouette instead of letting it stick out past the cheek on a roll
    ctx.save();
    ctx.beginPath();
    ctx.moveTo(pl.face[0].x, pl.face[0].y);
    for (let i = 1; i < pl.face.length; i++) ctx.lineTo(pl.face[i].x, pl.face[i].y);
    ctx.closePath();
    ctx.clip();
    drawTempleArm(ctx, pose, run, thickCm, item.temple, seed);
    ctx.restore();

    ctx.save();
    ctx.beginPath();
    ctx.rect(-srcW, -srcH, srcW * 3, srcH * 3);
    ctx.moveTo(pl.face[0].x, pl.face[0].y);
    for (let i = 1; i < pl.face.length; i++) ctx.lineTo(pl.face[i].x, pl.face[i].y);
    ctx.closePath();
    ctx.clip("evenodd");
    drawTempleArm(ctx, pose, hook, thickCm, item.temple, seed + 17);
    ctx.restore();
  } else {
    drawTempleArm(ctx, pose, run, thickCm, item.temple, seed);
  }
}

export type CompositeOptions = {
  /** mirror like a real mirror (live camera and sample photo are mirrored) */
  mirrored: boolean;
  /** scene behind the lenses; omit to draw the frame alone */
  source?: CanvasImageSource | null;
  rx?: Rx | null;
};

/** Draw the lens refraction and the frame image, both projected from `pl`. */
export function drawComposite(
  ctx: CanvasRenderingContext2D,
  img: HTMLImageElement,
  item: CatalogItem,
  pl: Placement,
  srcW: number,
  srcH: number,
  opts: CompositeOptions
) {
  const rig = frameRig(item, img);

  ctx.save();
  if (opts.mirrored) {
    ctx.translate(srcW, 0);
    ctx.scale(-1, 1);
  }
  const base = ctx.getTransform();

  // temple arms lie behind the frame front along the side of the head
  drawTemples3D(ctx, item, pl, rig, srcW, srcH);

  const rx = opts.rx;
  if (rx && !isPlano(rx) && opts.source && rig.lenses.length) {
    for (const lens of rig.lenses) {
      const m = frontMatrix(pl.pose, rig, lens.cx, lens.cy);
      ctx.save();
      ctx.transform(m[0], m[1], m[2], m[3], m[4], m[5]);
      drawRxLenses(ctx, base, opts.source, [lens], rx, rig.cmPerPx, pl.pose.s, srcW, srcH);
      ctx.restore();
    }
  }

  // draw the frame front as narrow vertical strips, each under its own local
  // affine, so the two lenses foreshorten and widen correctly with head turn
  const strips = 16;
  const sw = rig.imgW / strips;
  for (let i = 0; i < strips; i++) {
    const sx = i * sw;
    const x0 = sx - 0.6;
    const w = sw + 1.2;
    const m = frontMatrix(pl.pose, rig, sx + sw / 2, rig.imgH / 2);
    ctx.save();
    ctx.transform(m[0], m[1], m[2], m[3], m[4], m[5]);
    ctx.drawImage(img, x0, 0, w, rig.imgH, x0, 0, w, rig.imgH);
    ctx.restore();
  }

  ctx.restore();
}
