import { restoreDisplayFilters, serializeDisplayFilters } from './mapViewState';
import { DEFAULT_MAP_TWEET_FILTERS } from './defaults';

test('all filters round-trip without conflating photos, video and generic media', () => {
  const filters = { ...DEFAULT_MAP_TWEET_FILTERS, minLikes: 11, mediaOnly: false, photosOnly: true, videosOnly: true, verifiedOnly: true, keyword: 'hail', sortBy: 'date_asc' as const };
  expect(restoreDisplayFilters(serializeDisplayFilters(filters))).toEqual(filters);
});

test('legacy saved generic media filter remains usable', () => {
  expect(restoreDisplayFilters({ show_media_only: true })).toMatchObject({ mediaOnly: true, photosOnly: false, videosOnly: false });
});
