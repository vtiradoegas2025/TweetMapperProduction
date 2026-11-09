import { DEFAULT_TWEET_CONTROLS_CONFIG } from './defaults';

describe('TweetControls defaults', () => {
  test('starts with user-authoritative collection defaults', () => {
    expect(DEFAULT_TWEET_CONTROLS_CONFIG.minLikes).toBe(0);
    expect(DEFAULT_TWEET_CONTROLS_CONFIG.queryMode).toBe('guided');
    expect(DEFAULT_TWEET_CONTROLS_CONFIG.rawQuery).toBe('');
    expect(DEFAULT_TWEET_CONTROLS_CONFIG.severeWeatherOnly).toBe(false);
  });
});
