import React from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import './styles.css';

// ── Error boundary to catch silent crashes (black screen) ────────────────────
class ErrorBoundary extends React.Component<
  { children: React.ReactNode },
  { error: Error | null }
> {
  constructor(props: { children: React.ReactNode }) {
    super(props);
    this.state = { error: null };
  }
  static getDerivedStateFromError(error: Error) {
    return { error };
  }
  render() {
    if (this.state.error) {
      return (
        <div style={{
          padding: 20, color: '#f85149', fontFamily: 'monospace',
          background: '#0d1117', minHeight: '100vh', fontSize: 12,
        }}>
          <div style={{ fontSize: 16, marginBottom: 12 }}>❌ Extension Error</div>
          <div style={{ color: '#e6edf3', marginBottom: 8 }}>{this.state.error.message}</div>
          <pre style={{ color: '#8b949e', whiteSpace: 'pre-wrap', fontSize: 10 }}>
            {this.state.error.stack}
          </pre>
        </div>
      );
    }
    return this.props.children;
  }
}

const container = document.getElementById('root');
if (!container) throw new Error('Root element not found');
const root = createRoot(container);
root.render(
  <ErrorBoundary>
    <App />
  </ErrorBoundary>
);
