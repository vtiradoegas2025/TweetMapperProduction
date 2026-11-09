import { NavLink } from 'react-router-dom';
import { useIdentity } from '../../context/TeamContext';
import { ThemeToggle } from '../common/ThemeToggle';
import './workspace.css';

export function WorkspaceNav() {
  const { actor } = useIdentity();
  return <nav className="workspace-nav" aria-label="Workspace">
    <NavLink to="/" end>Projects</NavLink>
    <NavLink to="/operations">Operations</NavLink>
    <NavLink to="/autopilot">Autopilot</NavLink>
    <NavLink to="/team">Team</NavLink>
    <span className="workspace-analyst">{actor?.name}</span><ThemeToggle />
  </nav>;
}
export function bytes(value?: number) {
  if (typeof value !== 'number') return 'Not reported';
  if (value >= 1024 ** 3) return `${(value / 1024 ** 3).toFixed(1)} GB`;
  return `${(value / 1024 ** 2).toFixed(0)} MB`;
}
export function time(value?: string | number | null) {
  if (!value) return 'Not reported';
  const date = new Date(typeof value === 'number' ? value * 1000 : value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
}
