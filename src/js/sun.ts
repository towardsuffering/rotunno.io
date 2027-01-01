// Where the sun and moon are over St. Augustine, Florida (29.90 N, 81.31 W).
// The usual low-precision almanac formulas: the sun to a fraction of a degree, the moon to about half of one.
const LAT = 29.9012, LON = -81.3124, RAD = Math.PI / 180;
const { sin, cos, asin, acos, atan2 } = Math;

const daysSince2000 = (date: Date) => date.getTime() / 86_400_000 + 2440587.5 - 2451545;
const sunAnomaly = (days: number) => (357.529 + 0.98560028 * days) * RAD;
const sunLongitude = (days: number) => (280.459 + 0.98564736 * days + 1.915 * sin(sunAnomaly(days)) + 0.02 * sin(2 * sunAnomaly(days))) * RAD;

/** A direction in the sky, in radians: height above the horizon, and bearing clockwise from north. */
function place(days: number, lon: number, lat: number) {
  const tilt = (23.439 - 0.00000036 * days) * RAD;
  const ra = atan2(sin(lon) * cos(tilt) - Math.tan(lat) * sin(tilt), cos(lon));
  const dec = asin(sin(lat) * cos(tilt) + cos(lat) * sin(tilt) * sin(lon));
  const hour = (280.46061837 + 360.98564736629 * days + LON) * RAD - ra;
  const up = asin(sin(LAT * RAD) * sin(dec) + cos(LAT * RAD) * cos(dec) * cos(hour));
  const bearing = atan2(-sin(hour) * cos(dec), sin(dec) * cos(LAT * RAD) - cos(dec) * cos(hour) * sin(LAT * RAD));
  return { up, bearing: (bearing + 2 * Math.PI) % (2 * Math.PI) };
}

/** Degrees above the horizon. */
export function solarElevation(date: Date): number {
  const days = daysSince2000(date);
  return place(days, sunLongitude(days), 0).up / RAD;
}

export interface Moon {
  /** degrees above the horizon */
  up: number;
  /** degrees clockwise from north */
  bearing: number;
  /** share of the disc that is lit, 0 to 1 */
  lit: number;
  /** the angle sun, moon, earth in radians: 0 when full, pi when new */
  phase: number;
  /** which way the bright edge faces as you look at it, in radians: 0 is right, a quarter turn is up */
  limb: number;
  name: string;
}

export function moonNow(date: Date): Moon {
  const days = daysSince2000(date), g = sunAnomaly(days), sunLon = sunLongitude(days);
  const m = (134.963 + 13.064993 * days) * RAD, f = (93.272 + 13.22935 * days) * RAD, d = (297.85 + 12.190749 * days) * RAD;
  const lon = (218.316 + 13.176396 * days + 6.289 * sin(m) + 1.274 * sin(2 * d - m) + 0.658 * sin(2 * d) + 0.214 * sin(2 * m) - 0.186 * sin(g) - 0.114 * sin(2 * f)) * RAD;
  const lat = (5.128 * sin(f) + 0.281 * sin(m + f) + 0.278 * sin(m - f) + 0.173 * sin(2 * d - f)) * RAD;
  const moon = place(days, lon, lat), sun = place(days, sunLon, 0);
  const apart = acos(cos(lat) * cos(lon - sunLon)), phase = Math.PI - apart;
  // the bright edge faces the sun, along the shortest way across the sky
  const turn = sun.bearing - moon.bearing;
  const limb = atan2(sin(sun.up) * cos(moon.up) - cos(sun.up) * sin(moon.up) * cos(turn), cos(sun.up) * sin(turn));
  const age = ((((lon - sunLon) / RAD) % 360) + 360) % 360, wide = Math.min(age, 360 - age), way = age < 180;
  const name = wide < 8 ? "new moon" : wide < 84 ? `${way ? "waxing" : "waning"} crescent moon` : wide < 96 ? `${way ? "first" : "last"} quarter moon` : wide < 172 ? `${way ? "waxing" : "waning"} gibbous moon` : "full moon";
  // seen from the ground, the moon sits up to a degree lower than from the center of the earth
  return { up: moon.up / RAD - 0.95 * cos(moon.up), bearing: moon.bearing / RAD, lit: (1 + cos(phase)) / 2, phase, limb, name };
}

/** The moment to show: now, or ?at=2027-01-22T21:00-05:00 to preview another. */
export function sceneDate(): Date {
  const at = new URLSearchParams(location.search).get("at");
  const date = at ? new Date(at.replace(" ", "+")) : new Date();
  return Number.isNaN(date.getTime()) ? new Date() : date;
}
