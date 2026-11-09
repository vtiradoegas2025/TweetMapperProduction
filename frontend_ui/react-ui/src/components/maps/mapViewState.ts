import type { MapDisplayFilters } from '../../services/api';
import type { TweetFilters } from '../../types';
import { DEFAULT_MAP_TWEET_FILTERS } from './defaults';

export function restoreDisplayFilters(saved?: MapDisplayFilters): TweetFilters {
  const defaults = DEFAULT_MAP_TWEET_FILTERS;
  return {
    ...defaults,
    minLikes: saved?.min_likes ?? defaults.minLikes,
    locationClasses: saved?.location_class ? {
      exact: saved.location_class.includes('exact'),
      approximate: saved.location_class.includes('approximate'),
      unknown: saved.location_class.includes('unknown'),
    } : defaults.locationClasses,
    mediaOnly: saved?.show_media_only ?? false,
    photosOnly: saved?.photos_only ?? false,
    videosOnly: saved?.videos_only ?? false,
    verifiedOnly: saved?.verified_only ?? false,
    keyword: saved?.keyword ?? '',
    sortBy: saved?.sort_by ?? defaults.sortBy,
  };
}

export function serializeDisplayFilters(filters: TweetFilters): MapDisplayFilters {
  return {
    min_likes: filters.minLikes,
    location_class: Object.entries(filters.locationClasses).filter(([, enabled]) => enabled).map(([key]) => key),
    show_media_only: filters.mediaOnly,
    photos_only: filters.photosOnly,
    videos_only: filters.videosOnly,
    verified_only: filters.verifiedOnly,
    keyword: filters.keyword,
    sort_by: filters.sortBy,
  };
}
