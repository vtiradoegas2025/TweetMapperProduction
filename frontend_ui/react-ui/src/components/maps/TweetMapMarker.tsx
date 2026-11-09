import React, { useCallback, useMemo } from 'react';
import { CircleMarker, Popup } from 'react-leaflet';
import type L from 'leaflet';
import { Tweet } from '../../types';
import { TweetPopup } from './TweetPopup';
import { registerEvidenceMarker } from './mapLocate';
import { getTweetLonLat } from './tweetDomain';

interface TweetMapMarkerProps {
  tweet: Tweet;
  color: string;
  opacity: number;
}

/** Keep geographic inputs stable while unrelated radar frames rerender the map. */
export const TweetMapMarker = React.memo(function TweetMapMarker({ tweet, color, opacity }: TweetMapMarkerProps) {
  const coordinates = getTweetLonLat(tweet);
  const lon = coordinates?.[0];
  const lat = coordinates?.[1];
  const center = useMemo<[number, number] | null>(
    () => lat == null || lon == null ? null : [lat, lon], [lat, lon],
  );
  // Leaflet CircleMarker.setStyle redraws its geometry too. A new equivalent
  // options object during animated zoom can reproject it at the target zoom
  // while its SVG renderer is still animating from the previous zoom.
  const pathOptions = useMemo(() => ({ color, fillColor: color, fillOpacity: opacity, opacity, weight: 2 }), [color, opacity]);
  const register = useCallback((marker: L.CircleMarker | null) => registerEvidenceMarker(marker, 'tweet', tweet.id), [tweet.id]);
  if (!center) return null;
  return <CircleMarker ref={register} center={center} radius={6} pathOptions={pathOptions}>
    <Popup maxWidth={350} minWidth={280}><TweetPopup tweet={tweet} /></Popup>
  </CircleMarker>;
});
