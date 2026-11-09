import L from 'leaflet';
import { configureLeafletIcons } from './leafletAssets';
jest.mock('leaflet/dist/images/marker-icon.png', () => '/app/static/media/marker-icon.hash.png');
jest.mock('leaflet/dist/images/marker-icon-2x.png', () => '/app/static/media/marker-icon-2x.hash.png');
jest.mock('leaflet/dist/images/marker-shadow.png', () => '/app/static/media/marker-shadow.hash.png');

test('bundled ordinary, retina and shadow assets bypass the detected relative route prefix', () => {
  const originalRetina = L.Browser.retina;
  const marker = L.marker([35,-97]);
  L.Icon.Default.imagePath = 'wrong/project/path/';
  configureLeafletIcons();
  try {
    Object.defineProperty(L.Browser,'retina',{ configurable: true, value: false });
    expect(marker.options.icon!.createIcon().getAttribute('src')).toBe('/app/static/media/marker-icon.hash.png');
    expect(marker.options.icon!.createShadow().getAttribute('src')).toBe('/app/static/media/marker-shadow.hash.png');
    Object.defineProperty(L.Browser,'retina',{ configurable: true, value: true });
    expect(marker.options.icon!.createIcon().getAttribute('src')).toBe('/app/static/media/marker-icon-2x.hash.png');
    expect(marker.options.icon!.createShadow().getAttribute('src')).toBe('/app/static/media/marker-shadow.hash.png');
  } finally { Object.defineProperty(L.Browser,'retina',{ configurable: true, value: originalRetina }); }
});
