import { fireEvent, render, screen } from '@testing-library/react';
import { Tweet } from '../../types';
import { TweetPopup } from './TweetPopup';

const baseTweet = (media: NonNullable<Tweet['media']>): Tweet => ({
  id: '123',
  text: 'Tornado damage photo',
  author: { username: 'storm_chaser', name: 'Storm Chaser' },
  public_metrics: { like_count: 4, retweet_count: 2 },
  media,
});

describe('TweetPopup media', () => {
  test('renders every photo and opens an accessible full-screen preview', () => {
    render(<TweetPopup tweet={baseTweet(Array.from({ length: 5 }, (_, index) => ({
      type: 'photo' as const,
      url: `https://example.com/photo-${index}.jpg`,
      alt_text: `damage ${index}`,
    })))} />);

    expect(screen.getAllByRole('button', { name: /Expand damage/ })).toHaveLength(5);
    fireEvent.click(screen.getByRole('button', { name: 'Expand damage 4' }));
    expect(screen.getByRole('dialog', { name: 'Expanded tweet media' })).toBeInTheDocument();
    expect(screen.getByAltText('Expanded media')).toHaveAttribute('src', 'https://example.com/photo-4.jpg');
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  test('renders MP4 inline and falls back to the source tweet on playback error', () => {
    const { container } = render(<TweetPopup tweet={baseTweet([{
      type: 'video',
      url: 'https://example.com/video.mp4',
      preview_image_url: 'https://example.com/poster.jpg',
    }])} />);

    const video = container.querySelector('video');
    expect(video).not.toBeNull();
    expect(container.querySelector('source')).toHaveAttribute('src', 'https://example.com/video.mp4');
    fireEvent.error(video as HTMLVideoElement);
    expect(screen.getByRole('link', { name: /Watch on Twitter/ })).toHaveAttribute(
      'href', 'https://twitter.com/storm_chaser/status/123',
    );
  });

  test('uses a Twitter fallback immediately when no playable video URL exists', () => {
    render(<TweetPopup tweet={baseTweet([{
      type: 'video',
      preview_image_url: 'https://example.com/poster.jpg',
    }])} />);

    expect(screen.queryByRole('video')).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Watch on Twitter/ })).toBeInTheDocument();
    expect(screen.getByAltText('Video thumbnail')).toHaveAttribute('src', 'https://example.com/poster.jpg');
  });
});
