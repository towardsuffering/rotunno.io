// The iceberg's shape: cut crystals grown into each other. Each crystal is the space enclosed by a set of
// planes; every face is found exactly, by trimming a large square on that plane with all the others.
type V3 = [number, number, number];
type Plane = [number, number, number, number]; // unit normal, distance

const dot = (p: Plane, v: V3) => p[0] * v[0] + p[1] * v[1] + p[2] * v[2] - p[3];

function faces(planes: Plane[]): V3[][] {
  return planes.flatMap((plane, k) => {
    const n: V3 = [plane[0], plane[1], plane[2]];
    const helper: V3 = Math.abs(n[1]) < 0.9 ? [0, 1, 0] : [1, 0, 0];
    const cross = (a: V3, b: V3): V3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
    const u = cross(helper, n), len = Math.hypot(...u);
    const a = u.map((x) => (x / len) * 60) as V3, b = cross(n, a);
    const corner = (s: number, t: number): V3 => [0, 1, 2].map((i) => n[i] * plane[3] + a[i] * s + b[i] * t) as V3;
    let poly: V3[] = [corner(-1, -1), corner(1, -1), corner(1, 1), corner(-1, 1)];
    planes.forEach((other, j) => {
      if (j === k || !poly.length) return;
      const next: V3[] = [];
      poly.forEach((p, i) => {
        const q = poly[(i + 1) % poly.length], dp = dot(other, p), dq = dot(other, q);
        if (dp <= 0) next.push(p);
        if (dp <= 0 !== dq <= 0) next.push(p.map((x, c) => x + ((q[c] - x) * dp) / (dp - dq)) as V3);
      });
      poly = next;
    });
    return poly.length > 2 ? [poly] : [];
  });
}

export function icebergMesh() {
  let seed = 77;
  const rnd = () => {
    seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  // an uneven, stretched ball of planes
  const block = (c: V3, tall: number, wide: number, count: number): Plane[] =>
    Array.from({ length: count }, (_, i) => {
      const up = 1 - (2 * (i + 0.5)) / count, a = i * 2.39996 + rnd() * 0.9, flat = Math.sqrt(1 - up * up);
      const n = [(Math.cos(a) * flat) / wide, up / tall, (Math.sin(a) * flat) / wide], len = Math.hypot(...n);
      const [x, y, z] = n.map((v) => v / len);
      return [x, y, z, (0.86 + rnd() * 0.2) / len + x * c[0] + y * c[1] + z * c[2]];
    });
  // a spire: steep faces leaning in to a point, its foot buried in the block below
  const spire = (tip: V3, count: number, lean: number, waist: number): Plane[] => [
    ...Array.from({ length: count }, (_, i): Plane => {
      const a = ((i + rnd() * 0.75) / count) * Math.PI * 2, up = lean + (rnd() - 0.5) * 0.24, flat = Math.sqrt(1 - up * up);
      const x = Math.cos(a) * flat, z = Math.sin(a) * flat;
      return [x, up, z, x * tip[0] + up * tip[1] + z * tip[2] + rnd() * 0.22];
    }),
    // below the water it narrows again, so its foot ends out of sight inside the body
    ...Array.from({ length: 8 }, (_, i): Plane => {
      const a = ((i + 0.5) / 8) * Math.PI * 2, x = Math.cos(a) * 0.9, z = Math.sin(a) * 0.9;
      return [x, -0.436, z, x * tip[0] + z * tip[2] + waist * 0.9 + 0.436 * 1.2];
    }),
  ];
  const crystals = [
    spire([0.1, 3.75, 0], 9, 0.44, 2.35),
    spire([1.55, 2.15, 0.35], 8, 0.5, 1.7),
    spire([-1.25, 1.55, 0.5], 7, 0.52, 1.6),
    spire([0.75, 2.75, -0.7], 7, 0.42, 1.8),
    block([0.1, -2.5, 0.1], 2.75, 4.1, 34), // the shelf just under the water that the peaks stand on
    block([0.1, -4.4, 0], 4.5, 4.5, 40),
    block([1.7, -6.4, 0.4], 4.6, 3.3, 30),
    block([-1.5, -7.2, 0.6], 4.4, 3.2, 30),
    block([0.4, -10.4, 0], 6.4, 2.9, 30),
  ];
  const out: number[] = [];
  for (const planes of crystals) for (const poly of faces(planes)) for (let i = 1; i < poly.length - 1; i++) out.push(...poly[0], ...poly[i], ...poly[i + 1]);
  return new Float32Array(out);
}
