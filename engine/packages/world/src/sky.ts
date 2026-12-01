import type { EnvironmentState, WeatherKind } from '@yuri3d/schema';

/**
 * Where the sun and moon are, and what light and air the time and weather make. Pure numbers, so a
 * renderer only applies them and tests can check them.
 */

export type Vec3Tuple = [number, number, number];

/**
 * The sun's direction from the ground, unit length, x east, y up, z south. A simple solar position,
 * good to a degree or so, which is all lighting needs.
 */
export function sunDirection(time: number, dayOfYear: number, latitude: number): Vec3Tuple {
  const declination = ((-23.44 * Math.PI) / 180) * Math.cos(((2 * Math.PI) / 365) * (dayOfYear + 10));
  return celestial(time, declination, latitude);
}

/**
 * Roughly where the moon is: half a day behind the sun, moving through its phases over 29.5 days.
 * Its height follows the sun's opposite declination, which is close enough to light a night.
 */
export function moonDirection(time: number, dayOfYear: number, latitude: number): Vec3Tuple {
  const phase = moonPhase(dayOfYear);
  const declination = ((23.44 * Math.PI) / 180) * Math.cos(((2 * Math.PI) / 365) * (dayOfYear + 10)) * 0.9;
  return celestial((time + 12 - phase * 24 + 48) % 24, declination, latitude);
}

/** 0 new, 0.5 full. */
export function moonPhase(dayOfYear: number): number {
  return ((dayOfYear + 3) % 29.53) / 29.53;
}

function celestial(time: number, declination: number, latitude: number): Vec3Tuple {
  const hourAngle = ((time - 12) * 15 * Math.PI) / 180;
  const lat = (latitude * Math.PI) / 180;
  const sinAlt = Math.sin(lat) * Math.sin(declination) + Math.cos(lat) * Math.cos(declination) * Math.cos(hourAngle);
  const altitude = Math.asin(Math.max(-1, Math.min(1, sinAlt)));
  const cosAz = (Math.sin(declination) - Math.sin(altitude) * Math.sin(lat)) / (Math.cos(altitude) * Math.cos(lat) || 1e-6);
  let azimuth = Math.acos(Math.max(-1, Math.min(1, cosAz)));
  if (hourAngle > 0) azimuth = 2 * Math.PI - azimuth;
  // Azimuth is from north, clockwise: north is -z, east is +x.
  const horizontal = Math.cos(altitude);
  return [Math.sin(azimuth) * horizontal, Math.sin(altitude), -Math.cos(azimuth) * horizontal];
}

/** How much each weather covers the sky, darkens it and thickens the air. */
interface WeatherLook {
  clouds: number;
  /** How much of the sun gets through. */
  sun: number;
  /** Exponential fog density per metre. */
  fog: number;
  /** How grey the sky turns. */
  grey: number;
  rain: number;
  snow: number;
}

export const WEATHER_LOOK: Record<WeatherKind, WeatherLook> = {
  clear: { clouds: 0.12, sun: 1, fog: 0.00022, grey: 0, rain: 0, snow: 0 },
  cloudy: { clouds: 0.5, sun: 0.75, fog: 0.00035, grey: 0.2, rain: 0, snow: 0 },
  overcast: { clouds: 0.9, sun: 0.25, fog: 0.0006, grey: 0.65, rain: 0, snow: 0 },
  fog: { clouds: 0.7, sun: 0.3, fog: 0.012, grey: 0.6, rain: 0, snow: 0 },
  rain: { clouds: 0.95, sun: 0.15, fog: 0.0016, grey: 0.75, rain: 0.7, snow: 0 },
  storm: { clouds: 1, sun: 0.06, fog: 0.0026, grey: 0.9, rain: 1, snow: 0 },
  snow: { clouds: 0.9, sun: 0.25, fog: 0.0022, grey: 0.6, rain: 0, snow: 1 },
};

/** The weather's look part way through a change from one to another. */
export function blendWeather(environment: Pick<EnvironmentState, 'weather' | 'previous' | 'intensity'>): WeatherLook {
  const a = WEATHER_LOOK[environment.previous];
  const b = WEATHER_LOOK[environment.weather];
  const t = environment.intensity * environment.intensity * (3 - 2 * environment.intensity);
  const mix = (key: keyof WeatherLook) => a[key] + (b[key] - a[key]) * t;
  return { clouds: mix('clouds'), sun: mix('sun'), fog: mix('fog'), grey: mix('grey'), rain: mix('rain'), snow: mix('snow') };
}

export interface SkyLight {
  sun: Vec3Tuple;
  moon: Vec3Tuple;
  /** Linear colour times intensity of the direct light, sun or moon, whichever is up. */
  directColor: Vec3Tuple;
  directIntensity: number;
  /** Where the direct light comes from: the sun by day, the moon by night. */
  direct: Vec3Tuple;
  skyColor: Vec3Tuple;
  groundColor: Vec3Tuple;
  ambientIntensity: number;
  fogColor: Vec3Tuple;
  fogDensity: number;
  clouds: number;
  rain: number;
  snow: number;
  /** 0 by day, 1 in full night: how many windows are lit and how bright the stars are. */
  night: number;
  /** For the Preetham sky model. */
  turbidity: number;
  rayleigh: number;
}

const lerp = (a: number, b: number, t: number) => a + (b - a) * t;
const lerp3 = (a: Vec3Tuple, b: Vec3Tuple, t: number): Vec3Tuple => [lerp(a[0], b[0], t), lerp(a[1], b[1], t), lerp(a[2], b[2], t)];
const smooth = (edge0: number, edge1: number, x: number) => {
  const t = Math.max(0, Math.min(1, (x - edge0) / (edge1 - edge0)));
  return t * t * (3 - 2 * t);
};

/** Light, sky and air for a moment of the environment. */
export function skyLight(environment: EnvironmentState): SkyLight {
  const sun = sunDirection(environment.time, environment.dayOfYear, environment.latitude);
  const moon = moonDirection(environment.time, environment.dayOfYear, environment.latitude);
  const weather = blendWeather(environment);
  const altitude = sun[1];
  // Day from a little before sunrise; dusk is the band either side of the horizon.
  const day = smooth(-0.1, 0.12, altitude);
  const low = 1 - smooth(0.02, 0.35, altitude);
  const night = 1 - smooth(-0.18, 0.02, altitude);
  const sunWarm: Vec3Tuple = lerp3([1, 0.97, 0.92], [1, 0.62, 0.32], low);
  const moonUp = smooth(-0.05, 0.15, moon[1]);
  const fullness = 1 - Math.abs(moonPhase(environment.dayOfYear) - 0.5) * 2;
  const sunStrength = day * weather.sun * lerp(1, 0.45, low) * 3.2;
  const moonStrength = night * moonUp * (0.06 + 0.12 * fullness) * lerp(1, 0.3, weather.clouds);
  const useSun = altitude > -0.02 || moonStrength < 0.005;
  const clearSky: Vec3Tuple = lerp3([0.38, 0.55, 0.85], [0.75, 0.55, 0.45], low * 0.6);
  const greySky: Vec3Tuple = [0.55, 0.58, 0.62];
  const nightSky: Vec3Tuple = [0.02, 0.03, 0.06];
  const daySky = lerp3(clearSky, greySky, weather.grey);
  const skyColor = lerp3(nightSky, daySky, day);
  const groundColor = lerp3([0.02, 0.02, 0.025], lerp3([0.36, 0.33, 0.28], [0.3, 0.3, 0.3], weather.grey), day);
  const horizon: Vec3Tuple = lerp3(lerp3([0.72, 0.8, 0.9], [0.95, 0.62, 0.42], low * (1 - weather.grey)), [0.62, 0.64, 0.67], weather.grey);
  const fogColor = lerp3([0.015, 0.02, 0.035], horizon, smooth(-0.15, 0.1, altitude));
  return {
    sun,
    moon,
    direct: useSun ? sun : moon,
    directColor: useSun ? sunWarm : [0.62, 0.7, 0.95],
    directIntensity: useSun ? sunStrength : moonStrength,
    skyColor,
    groundColor,
    ambientIntensity: lerp(0.08, lerp(0.9, 1.25, weather.grey), day),
    fogColor,
    fogDensity: weather.fog,
    clouds: weather.clouds,
    rain: weather.rain,
    snow: weather.snow,
    night,
    turbidity: lerp(2.5, 12, weather.grey),
    rayleigh: lerp(1.2, 0.4, weather.grey) * lerp(1, 2.2, low),
  };
}
