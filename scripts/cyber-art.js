// Shared 2037 backdrop for the LinkedIn photo and cover (linkedin-avatar.html, linkedin-cover.html), matching
// src/components/CyberBackdrop.astro: soft aurora light, a perspective grid floor, and ribbons of fine light
// lines. No points, no stars. Each page sets W, H, dpr, and RIBBONS / FLOOR / CLEAR (optional).
//   RIBBONS: [[y0, amp, phase, freq, hue, strands, alpha], ...]  bundles of thin curves crossing the frame
//   FLOOR:   {hz, vx, alpha, ray?, row?} or null                 a grid plane running off to a horizon (ray, row: hues)
//   CLEAR:   {x0, x1, y0, y1} or null                            a box (the copy) the lines fade out behind

const cv = document.getElementById("c");
cv.width = W * dpr; cv.height = H * dpr; cv.style.width = W + "px"; cv.style.height = H + "px";
const g = cv.getContext("2d"); g.scale(dpr, dpr);
const HUES = { cyan: [34, 211, 238], sky: [56, 189, 248], green: [52, 211, 153], violet: [139, 92, 246], magenta: [217, 70, 239], amber: [251, 191, 36], coral: [251, 113, 90] };
const rgba = ([r, gg, b], a) => `rgba(${r},${gg},${b},${Math.max(0, a).toFixed(3)})`;

// how much a point should be dimmed because the copy sits there
function clearFade(x, y) {
  if (typeof CLEAR === "undefined" || !CLEAR) return 1;
  const dx = Math.max(CLEAR.x0 - x, 0, x - CLEAR.x1), dy = Math.max(CLEAR.y0 - y, 0, y - CLEAR.y1);
  const d = Math.hypot(dx, dy);
  return 0.18 + 0.82 * Math.min(1, d / 160);
}

// the floor: rays from a vanishing point and cross lines crowding toward the horizon
if (typeof FLOOR !== "undefined" && FLOOR) {
  const { hz, vx, alpha, ray = "cyan", row = "violet" } = FLOOR;
  g.lineWidth = 1;
  for (let n = -24; n <= 24; n++) {
    const bx = vx + n * (W / 9);
    const grd = g.createLinearGradient(0, hz, 0, H);
    grd.addColorStop(0, rgba(HUES[ray], 0)); grd.addColorStop(1, rgba(HUES[ray], alpha));
    g.strokeStyle = grd; g.beginPath(); g.moveTo(vx, hz); g.lineTo(bx, H + 40); g.stroke();
  }
  for (let j = 1; j <= 12; j++) {
    const f = Math.pow(j / 12, 1.9), y = hz + (H - hz) * f;
    g.strokeStyle = rgba(HUES[row], alpha * f); g.beginPath(); g.moveTo(0, y); g.lineTo(W, y); g.stroke();  // fades out at the horizon
  }
}

// ribbons: each a bundle of near-parallel sine strands that twist through each other, brighter at the core
for (const [y0, amp, phase, freq, hue, strands, alpha] of (typeof RIBBONS !== "undefined" ? RIBBONS : [])) {
  const col = HUES[hue];
  for (let s = 0; s < strands; s++) {
    const t = strands > 1 ? s / (strands - 1) - 0.5 : 0;
    const a = alpha * (1 - Math.abs(t) * 1.4);
    g.lineWidth = 0.8;
    let px = null, py = null;
    for (let x = -20; x <= W + 20; x += 6) {
      const u = x / W;
      const y = y0 + Math.sin(u * Math.PI * 2 * freq + phase) * amp + t * (26 + 22 * Math.sin(u * Math.PI * 2 * freq * 1.6 + phase * 2));
      if (px !== null) {
        const edge = Math.min(1, Math.min(x, W - x) / (W * 0.12) + 0.15);
        g.strokeStyle = rgba(col, a * edge * clearFade(x, y));
        g.beginPath(); g.moveTo(px, py); g.lineTo(x, y); g.stroke();
      }
      px = x; py = y;
    }
  }
}
