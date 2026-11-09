import { Component, ErrorInfo, ReactNode } from 'react';

// Only surface raw error detail (message + component stack) in development.
// In the production build we show a generic message so internal detail isn't
// leaked to the user or the console.
const IS_DEV = process.env.NODE_ENV !== 'production';

interface Props {
  children: ReactNode;
}

interface State {
  hasError: boolean;
  error: Error | null;
}

class ErrorBoundary extends Component<Props, State> {
  constructor(props: Props) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error: Error): State {
    return { hasError: true, error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    if (IS_DEV) {
      console.error('ErrorBoundary caught:', error, info.componentStack);
    } else {
      console.error('ErrorBoundary caught an unexpected error.');
    }
  }

  private handleReset = () => {
    this.setState({ hasError: false, error: null });
  };

  render() {
    if (this.state.hasError) {
      return (
        <div style={{
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'center',
          justifyContent: 'center',
          minHeight: '100vh',
          padding: '2rem',
          fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif',
          backgroundColor: '#f8fafc',
          color: '#1e293b',
        }}>
          <h1 style={{ fontSize: '1.5rem', marginBottom: '0.5rem' }}>Something went wrong</h1>
          <p style={{ color: '#64748b', marginBottom: '1rem', maxWidth: '480px', textAlign: 'center' }}>
            An unexpected error occurred. You can try recovering below, or reload the page.
          </p>
          {IS_DEV && this.state.error && (
            <pre style={{
              background: '#f1f5f9',
              padding: '1rem',
              borderRadius: '6px',
              fontSize: '0.8rem',
              maxWidth: '600px',
              overflow: 'auto',
              marginBottom: '1rem',
              color: '#dc2626',
            }}>
              {this.state.error.message}
            </pre>
          )}
          <div style={{ display: 'flex', gap: '0.75rem' }}>
            <button
              onClick={this.handleReset}
              style={{
                padding: '0.5rem 1rem',
                borderRadius: '6px',
                border: '1px solid #cbd5e1',
                background: '#fff',
                cursor: 'pointer',
                fontSize: '0.875rem',
              }}
            >
              Try Again
            </button>
            <button
              onClick={() => window.location.reload()}
              style={{
                padding: '0.5rem 1rem',
                borderRadius: '6px',
                border: 'none',
                background: '#3b82f6',
                color: '#fff',
                cursor: 'pointer',
                fontSize: '0.875rem',
              }}
            >
              Reload Page
            </button>
          </div>
        </div>
      );
    }

    return this.props.children;
  }
}

export default ErrorBoundary;
