/**
 * Tweet Popup Component
 * Displays tweet details with inline photo/video support
 */
import React, { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { Tweet, TweetMedia } from '../../types';
import { linkifyTweetText } from './linkifyTweetText';
import './TweetPopup.css';

interface TweetPopupProps {
  tweet: Tweet;
  showLocationBadge?: boolean;
}

export const TweetPopup: React.FC<TweetPopupProps> = ({ tweet, showLocationBadge = true }) => {
  const [expandedImage, setExpandedImage] = useState<string | null>(null);
  const [failedVideos, setFailedVideos] = useState<Set<number>>(new Set());
  const [failedPhotos, setFailedPhotos] = useState<Set<number>>(new Set());
  const [avatarFailed, setAvatarFailed] = useState(false);

  const username = tweet.author?.username || 'unknown';
  const displayName = tweet.author?.name || username;
  const profileImage = tweet.author?.profile_image_url;
  const isVerified = tweet.author?.verified;
  const likes = tweet.public_metrics?.like_count || 0;
  const retweets = tweet.public_metrics?.retweet_count || 0;
  const locationClass = tweet.location_class || 'unknown';
  const media = tweet.media || [];
  const tweetUrl = `https://twitter.com/${username}/status/${tweet.id}`;

  const markVideoFailed = (index: number) => {
    setFailedVideos((prev) => {
      const next = new Set(prev);
      next.add(index);
      return next;
    });
  };

  const markPhotoFailed = (index: number) => {
    setFailedPhotos((prev) => {
      const next = new Set(prev);
      next.add(index);
      return next;
    });
  };

  useEffect(() => {
    if (!expandedImage) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setExpandedImage(null);
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [expandedImage]);
  
  const formatDate = (dateStr?: string) => {
    if (!dateStr) return '';
    try {
      const date = new Date(dateStr);
      return date.toLocaleDateString('en-US', {
        month: 'short',
        day: 'numeric',
        hour: 'numeric',
        minute: '2-digit',
      });
    } catch {
      return dateStr;
    }
  };

  const getLocationBadgeClass = () => {
    switch (locationClass) {
      case 'exact': return 'location-badge-exact';
      case 'approximate': return 'location-badge-approx';
      default: return 'location-badge-unknown';
    }
  };

  const getLocationIcon = () => {
    switch (locationClass) {
      case 'exact': return '📍';
      case 'approximate': return '📌';
      default: return '❓';
    }
  };

  const renderMedia = (mediaItem: TweetMedia, index: number) => {
    if (mediaItem.type === 'photo') {
      const photoUrl = mediaItem.url;
      if (!photoUrl || failedPhotos.has(index)) {
        return (
          <div key={index} className="media-item media-photo-fallback">
            <a
              href={tweetUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="video-play-link"
            >
              Open photo on Twitter
            </a>
          </div>
        );
      }

      return (
        <button
          type="button"
          key={index} 
          className="media-item media-photo"
          onClick={() => setExpandedImage(photoUrl)}
          aria-label={`Expand ${mediaItem.alt_text || `photo ${index + 1}`}`}
        >
          <img 
            src={photoUrl}
            alt={mediaItem.alt_text || `Media ${index + 1}`}
            loading="lazy"
            onError={() => markPhotoFailed(index)}
          />
        </button>
      );
    }
    
    if (mediaItem.type === 'video' || mediaItem.type === 'animated_gif') {
      if (!mediaItem.url || failedVideos.has(index)) {
        // Fallback to thumbnail with link
        return (
          <div key={index} className="media-item media-video-fallback">
            {mediaItem.preview_image_url && (
              <img 
                src={mediaItem.preview_image_url} 
                alt="Video thumbnail"
                onError={(event) => { event.currentTarget.style.display = 'none'; }}
              />
            )}
            <div className="video-overlay">
              <a 
                href={tweetUrl} 
                target="_blank" 
                rel="noopener noreferrer"
                className="video-play-link"
              >
                ▶ Watch on Twitter
              </a>
            </div>
          </div>
        );
      }
      
      return (
        <div key={index} className="media-item media-video">
          <video 
            controls 
            preload="metadata"
            poster={mediaItem.preview_image_url}
            onError={() => markVideoFailed(index)}
          >
            <source src={mediaItem.url} type="video/mp4" />
            Your browser does not support video playback.
          </video>
        </div>
      );
    }
    
    return null;
  };

  return (
    <div className="tweet-popup-container">
      {/* Header */}
      <div className="tweet-header">
        <div className="tweet-author">
          {profileImage && !avatarFailed ? (
            <img
              src={profileImage}
              alt={username}
              className="author-avatar"
              onError={() => setAvatarFailed(true)}
            />
          ) : (
            <div className="author-avatar-placeholder">
              {username[0]?.toUpperCase() || '?'}
            </div>
          )}
          <div className="author-info">
            <div className="author-name">
              {displayName}
              {isVerified && <span className="verified-badge" title="Verified">✓</span>}
            </div>
            <div className="author-handle">@{username}</div>
          </div>
        </div>
        {tweet.created_at && (
          <div className="tweet-date">{formatDate(tweet.created_at)}</div>
        )}
      </div>

      {/* Text Content — URLs, @mentions, and #hashtags become clickable links */}
      <div className="tweet-text">{linkifyTweetText(tweet.text)}</div>

      {/* Media Grid */}
      {media.length > 0 && (
        <div className={`tweet-media-grid media-count-${Math.min(media.length, 4)} ${media.length > 4 ? 'media-count-many' : ''}`}>
          {media.map((item, index) => renderMedia(item, index))}
        </div>
      )}

      {/* Footer */}
      <div className="tweet-footer">
        <div className="tweet-metrics">
          <span className="metric">
            <span className="metric-icon">❤️</span>
            {likes.toLocaleString()}
          </span>
          <span className="metric">
            <span className="metric-icon">🔄</span>
            {retweets.toLocaleString()}
          </span>
        </div>
        
        {showLocationBadge && (
          <div className={`location-badge ${getLocationBadgeClass()}`}>
            {getLocationIcon()} {locationClass}
          </div>
        )}
      </div>

      {/* View on Twitter link */}
      <a 
        href={tweetUrl}
        target="_blank"
        rel="noopener noreferrer"
        className="tweet-link"
      >
        View on Twitter →
      </a>

      {/* Expanded Image Modal */}
      {expandedImage && createPortal(
        <div className="image-modal" role="dialog" aria-modal="true" aria-label="Expanded tweet media" onClick={() => setExpandedImage(null)}>
          <img src={expandedImage} alt="Expanded media" onClick={(event) => event.stopPropagation()} />
          <button type="button" aria-label="Close expanded media" className="modal-close" onClick={() => setExpandedImage(null)}>×</button>
        </div>,
        document.body,
      )}
    </div>
  );
};
