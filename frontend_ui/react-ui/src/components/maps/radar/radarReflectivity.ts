import { RadarFieldKey, RadarReflectivityFloor, RadarWeakEchoFilter } from '../../../types';

export const DEFAULT_REFLECTIVITY_FLOOR: RadarReflectivityFloor = 15;
export function normalizeReflectivityFloor(value: unknown): RadarReflectivityFloor {
  return value === 0 || value === 10 || value === 15 || value === 20 ? value : DEFAULT_REFLECTIVITY_FLOOR;
}

export function supportedReflectivityFloor(field: RadarFieldKey, floor: RadarReflectivityFloor, capability?: RadarWeakEchoFilter): RadarReflectivityFloor {
  return field === 'reflectivity' && capability?.supported && capability.options?.includes(floor) ? floor : 0;
}

export function reflectivityTileUrl(url: string, field: RadarFieldKey, floor: RadarReflectivityFloor): string {
  return field === 'reflectivity' && floor !== 0 ? `${url}${url.includes('?') ? '&' : '?'}min_dbz=${floor}` : url;
}
