import { fireEvent, render, screen } from '@testing-library/react';
import { SidebarSection } from './SidebarSection';

beforeEach(() => localStorage.clear());

test('sidebar sections collapse without discarding values and remember the choice on remount', () => {
  const panel=()=><SidebarSection title="My view" storageKey="sidebar-test"><label>View name<input defaultValue="Personal viewport" /></label></SidebarSection>;
  const first=render(panel());
  fireEvent.change(screen.getByLabelText('View name'),{target:{value:'Storm review'}});
  fireEvent.click(screen.getByRole('button',{name:'My view'}));
  expect(screen.getByRole('button',{name:'My view'})).toHaveAttribute('aria-expanded','false');
  expect(screen.getByLabelText('View name')).not.toBeVisible();
  fireEvent.click(screen.getByRole('button',{name:'My view'}));
  expect(screen.getByLabelText('View name')).toHaveValue('Storm review');
  fireEvent.click(screen.getByRole('button',{name:'My view'}));
  first.unmount();render(panel());
  expect(screen.getByRole('button',{name:'My view'})).toHaveAttribute('aria-expanded','false');
});

test('an unsaved view remains apparent while its actions are collapsed', () => {
  render(<SidebarSection title="My view" storageKey="sidebar-badge-test" badge="Unsaved changes"><button>Save my view</button></SidebarSection>);
  fireEvent.click(screen.getByRole('button',{name:'My view'}));
  expect(screen.getByRole('button',{name:'My view Unsaved changes'})).toBeInTheDocument();
  expect(screen.queryByRole('button',{name:'Save my view'})).not.toBeInTheDocument();
});
