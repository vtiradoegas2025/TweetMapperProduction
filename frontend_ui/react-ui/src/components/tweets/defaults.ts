export type TweetSearchMode = 'guided' | 'advanced' | 'raw';

export interface TweetControlsConfig {
  minLikes: number;
  maxResults: number;
  searchesPerMinute: number;
  hashtags: string[];
  extraTerms: string[];
  blockedUsers: string[];
  locationKeywords: string[];
  queryMode: TweetSearchMode;
  rawQuery: string;
  verifiedOnly: boolean;
  mediaRequired: boolean;
  severeWeatherOnly: boolean;
  guidedPresets: string[];
}

export const DEFAULT_TWEET_CONTROLS_CONFIG: TweetControlsConfig = {
  minLikes: 0,
  maxResults: 200,
  searchesPerMinute: 10,
  hashtags: [],
  extraTerms: [],
  blockedUsers: [],
  locationKeywords: [],
  queryMode: 'guided',
  rawQuery: '',
  verifiedOnly: false,
  mediaRequired: false,
  severeWeatherOnly: false,
  guidedPresets: ['damage', 'tornado'],
};
