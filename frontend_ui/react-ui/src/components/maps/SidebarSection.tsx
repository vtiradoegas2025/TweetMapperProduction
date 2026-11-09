import { ReactNode, useId } from 'react';
import { usePersistentState } from '../../hooks/usePersistentState';

/** Personal panel visibility never changes its controls or shared project state. */
export function SidebarSection({ title, storageKey, badge, className = '', children }: {
  title: string; storageKey: string; badge?: string | null; className?: string; children: ReactNode;
}) {
  const [collapsed, setCollapsed] = usePersistentState(storageKey, false);
  const id = useId();
  return <section className={`sidebar-section sidebar-disclosure ${className}`} aria-label={title}>
    <h3 className="sidebar-title"><button type="button" className="sidebar-section-toggle" aria-expanded={!collapsed}
      aria-controls={id} onClick={() => setCollapsed((value) => !value)}>
      <span>{title}</span>{collapsed && badge && <span className="sidebar-section-badge">{badge}</span>}
      <span className="toggle-arrow" aria-hidden="true">{collapsed ? '▸' : '▾'}</span>
    </button></h3>
    <div id={id} className="sidebar-section-body" hidden={collapsed}>{children}</div>
  </section>;
}
