import { useEffect, useState } from 'react';
import { domainsAPI } from '../../services/api';
import { Domain } from '../../types';
import { canonicalJSON } from '../../utils/canonicalJSON';

export function domainContextKey(domain?: Domain | null): string {
  return canonicalJSON({ geojson: domain?.geojson || null, collection_config: domain?.collection_config || null, executed_at: domain?.executed_at || null });
}

export function SharedDomainNotice({ projectKey, domain, loaded, revision, onReload = () => window.location.reload(), onStaleChange }: { projectKey: string; domain?: Domain | null; loaded: boolean; revision?: number; onReload?: () => void; onStaleChange?: (stale: boolean) => void }) {
  const [changed, setChanged] = useState(false);
  const [unverified, setUnverified] = useState(false);
  const [retry, setRetry] = useState(0);
  const current = domainContextKey(domain);
  useEffect(() => {
    if (!loaded || revision == null) return;
    onStaleChange?.(true);
    let disposed = false;
    domainsAPI.get(projectKey).then((response) => {
      if (disposed) return;
      const stale = domainContextKey(response.data.domain) !== current;
      setChanged(stale); setUnverified(false); onStaleChange?.(stale);
    }).catch((error) => {
      if (disposed) return;
      if (error?.response?.status === 404) { const stale = domainContextKey(null) !== current; setChanged(stale); setUnverified(false); onStaleChange?.(stale); }
      else setUnverified(true);
    });
    return () => { disposed = true; };
  }, [projectKey, loaded, revision, current, retry, onStaleChange]);
  if (!changed && !unverified) return null;
  return <div className="map-context-notice" role="alert">
    <span>{changed ? 'The shared domain or collection window changed. This map still shows the context you opened; reload before continuing analysis.' : 'The latest shared domain could not be verified. Your current map remains visible.'}</span>
    {changed ? <button className="btn-secondary" onClick={onReload}>Reload project context</button> : <button className="btn-secondary" onClick={() => setRetry((value) => value + 1)}>Check shared context again</button>}
  </div>;
}
