import React from 'react';
import { render, screen } from '@testing-library/react';
import { linkifyTweetText } from './linkifyTweetText';

const Wrapper: React.FC<{ text: string | undefined | null }> = ({ text }) => (
  <div data-testid="out">{linkifyTweetText(text)}</div>
);

describe('linkifyTweetText', () => {
  it('returns plain text unchanged when there are no links', () => {
    render(<Wrapper text="Tornado spotted near Norman" />);
    expect(screen.getByTestId('out')).toHaveTextContent(
      'Tornado spotted near Norman',
    );
    // No anchor tags should have been added
    expect(screen.queryByRole('link')).toBeNull();
  });

  it('linkifies URLs and points the anchor at the original href', () => {
    render(<Wrapper text="see https://example.com/storm for radar" />);
    const link = screen.getByRole('link');
    expect(link).toHaveAttribute('href', 'https://example.com/storm');
    expect(link).toHaveTextContent('https://example.com/storm');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  });

  it('strips trailing punctuation off URLs so the link works', () => {
    render(<Wrapper text="see https://example.com/storm." />);
    const link = screen.getByRole('link');
    // The trailing period must NOT be part of the href
    expect(link).toHaveAttribute('href', 'https://example.com/storm');
    // But it should still appear in the rendered output
    expect(screen.getByTestId('out')).toHaveTextContent(
      'see https://example.com/storm.',
    );
  });

  it('linkifies @mentions to twitter.com/<handle>', () => {
    render(<Wrapper text="thanks @nws_norman for the warning" />);
    const link = screen.getByRole('link');
    expect(link).toHaveAttribute('href', 'https://twitter.com/nws_norman');
    expect(link).toHaveTextContent('@nws_norman');
  });

  it('linkifies #hashtags to the twitter hashtag page', () => {
    render(<Wrapper text="big storm #okwx today" />);
    const link = screen.getByRole('link');
    expect(link).toHaveAttribute('href', 'https://twitter.com/hashtag/okwx');
    expect(link).toHaveTextContent('#okwx');
  });

  it('handles multiple tokens in a single tweet', () => {
    render(
      <Wrapper text="@chaser1 see https://example.com #okwx #hail" />,
    );
    const links = screen.getAllByRole('link');
    expect(links).toHaveLength(4);
    expect(links[0]).toHaveAttribute('href', 'https://twitter.com/chaser1');
    expect(links[1]).toHaveAttribute('href', 'https://example.com');
    expect(links[2]).toHaveAttribute('href', 'https://twitter.com/hashtag/okwx');
    expect(links[3]).toHaveAttribute('href', 'https://twitter.com/hashtag/hail');
  });

  it('returns empty string when text is undefined', () => {
    render(<Wrapper text={undefined} />);
    expect(screen.getByTestId('out')).toBeEmptyDOMElement();
  });

  it('returns empty string when text is null', () => {
    render(<Wrapper text={null} />);
    expect(screen.getByTestId('out')).toBeEmptyDOMElement();
  });

  it('does not interpret HTML in the tweet text (XSS guard)', () => {
    // The popup pipeline calls html.unescape on the backend, so any
    // remaining markup is literal — and React text interpolation must
    // never render it as HTML.
    const evil = '<script>alert(1)</script>';
    const { container } = render(<Wrapper text={evil} />);
    // The literal characters should appear as text
    expect(container.textContent).toBe(evil);
    // But no actual <script> tag should be created
    expect(container.querySelector('script')).toBeNull();
  });
});
