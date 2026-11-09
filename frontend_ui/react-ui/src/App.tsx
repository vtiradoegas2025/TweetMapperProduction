/**
 * Main App Component
 */
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom';
import { AppProvider } from './context/AppContext';
import { ProjectList } from './components/projects/ProjectList';
import { IdentityProvider } from './context/TeamContext';
import { OperationsPage } from './components/workspace/OperationsPage';
import { TeamPage } from './components/workspace/TeamPage';
import { AutopilotPage } from './components/workspace/AutopilotPage';
import { ProjectView } from './components/projects/ProjectView';
import ErrorBoundary from './components/common/ErrorBoundary';
import './App.css';

function App() {
  const configuredBasePath = (process.env.REACT_APP_BASE_PATH || '/').trim();
  const normalizedBasePath =
    configuredBasePath === '/' || configuredBasePath === ''
      ? undefined
      : `/${configuredBasePath.replace(/^\/+|\/+$/g, '')}`;

  return (
    <ErrorBoundary>
      <BrowserRouter basename={normalizedBasePath}>
        <IdentityProvider>
          <AppProvider>
          <div className="App">
            <Routes>
              <Route path="/" element={<ProjectList />} />
              <Route path="/project/:id/*" element={<ProjectView />} />
              <Route path="/operations" element={<OperationsPage />} />
              <Route path="/team" element={<TeamPage />} />
              <Route path="/autopilot" element={<AutopilotPage />} />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </div>
          </AppProvider>
        </IdentityProvider>
      </BrowserRouter>
    </ErrorBoundary>
  );
}

export default App;
