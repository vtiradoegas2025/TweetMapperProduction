/**
 * Tweet text linkifier.
 *
 * Converts URLs, @mentions, and #hashtags inside a tweet body into clickable
 * anchors WITHOUT using dangerouslySetInnerHTML — we walk the string with a
 * regex and emit React elements directly. This keeps the renderer XSS-safe:
 * tweet text is never interpreted as HTML.
 */
import React from 'react';

// Match (in order):
//   1) http(s)://... URLs (greedy until whitespace; trailing punctuation
//      gets stripped before render)
//   2) @username (1-15 word chars, Twitter's documented handle limit)
//   3) #hashtag (one or more word chars, including underscores)
const TOKEN_PATTERN = /(https?:\/\/[^\s]+)|(@\w{1,15})|(#\w+)/g;

// Trailing punctuation we don't want included in a URL link
const TRAILING_URL_PUNCT = /[.,!?:;)\]}'"]+$/;

const linkClassName = 'tweet-text-link';

const renderLink = (
  href: string,
  label: string,
  key: number,
): React.ReactElement => (
  <a
    key={key}
    href={href}
    target="_blank"
    rel="noopener noreferrer"
    className={linkClassName}
    // Stop propagation so clicks inside a Leaflet popup don't bubble up
    // to the marker / map.
    onClick={(e) => e.stopPropagation()}
  >
    {label}
  </a>
);

export const linkifyTweetText = (text: string | undefined | null): React.ReactNode => {
  if (!text) {
    return text || '';
  }

  const parts: React.ReactNode[] = [];
  let lastIndex = 0;
  let key = 0;
  // Reset regex state because TOKEN_PATTERN is module-scoped and stateful.
  TOKEN_PATTERN.lastIndex = 0;
  let match: RegExpExecArray | null;

  while ((match = TOKEN_PATTERN.exec(text)) !== null) {
    const tokenStart = match.index;
    const fullToken = match[0];

    // Push any plain text before this match
    if (tokenStart > lastIndex) {
      parts.push(text.slice(lastIndex, tokenStart));
    }

    if (fullToken.startsWith('http')) {
      // Strip trailing punctuation off the URL so "see https://x.com/y."
      // doesn't end up linking to "https://x.com/y." (which 404s).
      const trailingMatch = fullToken.match(TRAILING_URL_PUNCT);
      const trailing = trailingMatch ? trailingMatch[0] : '';
      const url = trailing ? fullToken.slice(0, -trailing.length) : fullToken;
      parts.push(renderLink(url, url, key++));
      if (trailing) {
        parts.push(trailing);
      }
    } else if (fullToken.startsWith('@')) {
      const handle = fullToken.slice(1);
      parts.push(renderLink(`https://twitter.com/${handle}`, fullToken, key++));
    } else if (fullToken.startsWith('#')) {
      const tag = fullToken.slice(1);
      parts.push(
        renderLink(`https://twitter.com/hashtag/${tag}`, fullToken, key++),
      );
    }

    lastIndex = TOKEN_PATTERN.lastIndex;
  }

  if (lastIndex < text.length) {
    parts.push(text.slice(lastIndex));
  }

  return parts.length > 0 ? parts : text;
};
