import { TweetFilters } from '../../types';

// Default filters: exact + approximate ON by default
export const DEFAULT_MAP_TWEET_FILTERS: TweetFilters = {
  locationClasses: {
    exact: true,
    approximate: true,
    unknown: false,
  },
  mediaOnly: false,
  photosOnly: false,
  videosOnly: false,
  minLikes: 0,
  verifiedOnly: false,
  keyword: '',
  sortBy: 'likes_desc',
};

/**
 * A fresh browser session may have no client-side layer selection cache yet,
 * while the executed domain has already loaded from the backend. Map readiness
 * must treat that server-authoritative GeoJSON as data; otherwise users have to
 * visit Domain Selection before Deployment Map will generate.
 */
export const readyDomainFeatureCount = (
  domainGeoJSON: GeoJSON.FeatureCollection | null | undefined,
  visibleLayerCount: number,
): number => domainGeoJSON?.features?.length || visibleLayerCount;
