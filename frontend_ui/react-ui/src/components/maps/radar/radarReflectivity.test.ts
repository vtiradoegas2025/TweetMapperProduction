import { normalizeReflectivityFloor, reflectivityTileUrl, supportedReflectivityFloor } from './radarReflectivity';

test('Off remains zero and unsupported stored values fall back to15dBZ', () => {
  expect([0,10,15,20].map(normalizeReflectivityFloor)).toEqual([0,10,15,20]);
  expect([undefined,null,false,14,'0'].map(normalizeReflectivityFloor)).toEqual([15,15,15,15,15]);
});

test('only supported reflectivity variants receive a threshold query', () => {
  const capability = { supported:true, options:[10,15,20] };
  expect(supportedReflectivityFloor('reflectivity',20,capability)).toBe(20);
  expect(supportedReflectivityFloor('reflectivity',20,{supported:false,options:[]})).toBe(0);
  expect(supportedReflectivityFloor('reflectivity',20)).toBe(0);
  expect(supportedReflectivityFloor('velocity',20,capability)).toBe(0);
  const raw='/api/radar/P/tile/L/0/reflectivity/{z}/{x}/{y}.png';
  expect(reflectivityTileUrl(raw,'reflectivity',15)).toBe(raw+'?min_dbz=15');
  expect(reflectivityTileUrl(raw+'?v=2','reflectivity',20)).toBe(raw+'?v=2&min_dbz=20');
  expect(reflectivityTileUrl(raw,'reflectivity',0)).toBe(raw);
  for(const field of ['velocity','cc','zdr'] as const)expect(reflectivityTileUrl(raw,field,20)).toBe(raw);
});
