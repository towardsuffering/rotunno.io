// Turns the site's live iceberg scene (src/components/Horizon.astro) into a still for share images and covers.
// Run it in the page before anything else loads, with reduced motion on (the scene then draws one frame), after
// setting window.STILL = { x, size, turn, water, sun: [x, y] }: the iceberg's place across the frame (0 to 1), its
// size (1 is the homepage), its turn, the height of the waterline (0 to 1) and the sun's place (x 0 to 1, y above
// the water). Then read document.querySelector(".horizon canvas").toDataURL(). Add ?sun=<degrees> for the hour.
(() => {
  const S = window.STILL, over = 2; // drawn at twice the size, for clean edges when scaled down
  const size = Object.fromEntries(["width", "height"].map((k) => [k, Object.getOwnPropertyDescriptor(HTMLCanvasElement.prototype, k)]));
  for (const k of ["width", "height"])
    Object.defineProperty(HTMLCanvasElement.prototype, k, {
      get() { return size[k].get.call(this) / over; },
      set(v) { size[k].set.call(this, v * over); },
    });
  const getContext = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function (type, options) {
    return getContext.call(this, type, { ...options, preserveDrawingBuffer: true });
  };
  const gl = WebGL2RenderingContext.prototype, names = new WeakMap();
  const { getUniformLocation, uniform1f, uniform2f, uniform4f, viewport } = gl;
  gl.getUniformLocation = function (program, name) {
    const at = getUniformLocation.call(this, program, name);
    if (at) names.set(at, name);
    return at;
  };
  gl.viewport = function (x, y, w, h) { viewport.call(this, x, y, w * over, h * over); };
  const asp = () => innerWidth / innerHeight;
  const fixed = { C: 0, D: 0, K: 1, L: S.water, HZ: S.water, BASE: S.water };
  gl.uniform1f = function (at, v) { uniform1f.call(this, at, fixed[names.get(at)] ?? v); };
  gl.uniform2f = function (at, a, b) {
    if (names.get(at) === "R") uniform2f.call(this, at, a * over, b * over);
    else uniform2f.call(this, at, (S.sun[0] - 0.5) * asp(), S.sun[1]);
  };
  gl.uniform4f = function (at) { uniform4f.call(this, at, (S.x - 0.5) * asp(), 9, S.size, S.turn); };
})();
