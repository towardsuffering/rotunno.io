// Where the sun is over St. Augustine, Florida (29.90 N, 81.31 W), in degrees above the horizon.
// The usual low-precision almanac formula: good to a fraction of a degree.
const LAT = 29.9012, LON = -81.3124, RAD = Math.PI / 180;

export function solarElevation(date: Date): number {
  const days = date.getTime() / 86_400_000 + 2440587.5 - 2451545;
  const g = (357.529 + 0.98560028 * days) * RAD;
  const lambda = (280.459 + 0.98564736 * days + 1.915 * Math.sin(g) + 0.02 * Math.sin(2 * g)) * RAD;
  const tilt = (23.439 - 0.00000036 * days) * RAD;
  const ra = Math.atan2(Math.cos(tilt) * Math.sin(lambda), Math.cos(lambda));
  const dec = Math.asin(Math.sin(tilt) * Math.sin(lambda));
  const hour = (280.46061837 + 360.98564736629 * days + LON) * RAD - ra;
  return Math.asin(Math.sin(LAT * RAD) * Math.sin(dec) + Math.cos(LAT * RAD) * Math.cos(dec) * Math.cos(hour)) / RAD;
}
