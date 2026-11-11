// ==============================================================================
// File: src/components/ui/ErrorBoundary.tsx
// Description: Fail-Closed Institutional Error Boundary for Dashboard Panels (UX-026)
// ==============================================================================

import { Component, type ErrorInfo, type ReactNode } from 'react';

interface ErrorBoundaryProps {
  children: ReactNode;
  resetKey?: unknown;
  fallbackTitle?: string;
}

interface ErrorBoundaryState {
  hasError: boolean;
  error: Error | null;
  prevResetKey?: unknown;
}

export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  constructor(props: ErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false, error: null, prevResetKey: props.resetKey };
  }

  static getDerivedStateFromError(error: Error): Partial<ErrorBoundaryState> {
    return { hasError: true, error };
  }

  static getDerivedStateFromProps(
    props: ErrorBoundaryProps,
    state: ErrorBoundaryState
  ): Partial<ErrorBoundaryState> | null {
    if (state.hasError && props.resetKey !== state.prevResetKey) {
      return { hasError: false, error: null, prevResetKey: props.resetKey };
    }
    if (props.resetKey !== state.prevResetKey) {
      return { prevResetKey: props.resetKey };
    }
    return null;
  }

  override componentDidCatch(error: Error, errorInfo: ErrorInfo): void {
    console.error('[ErrorBoundary caught panel error]:', error, errorInfo);
  }

  handleReload = (): void => {
    this.setState({ hasError: false, error: null });
  };

  override render(): ReactNode {
    if (this.state.hasError) {
      return (
        <div
          role="alert"
          style={{
            margin: '24px auto',
            maxWidth: '1200px',
            border: '1px solid var(--color-loss, #F43F5E)',
            borderRadius: 'var(--radius-card, 4px)',
            background: 'var(--token-surface-1, var(--color-well, #181A20))',
            padding: '24px',
            color: 'var(--color-ink)',
            fontFamily: 'var(--font-sans)',
            boxShadow: 'var(--shadow-card)',
          }}
        >
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              paddingBottom: '14px',
              borderBottom: '1px solid var(--color-loss-border, rgba(244, 63, 94, 0.32))',
              marginBottom: '16px',
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
              <span
                style={{
                  display: 'inline-block',
                  width: '8px',
                  height: '8px',
                  borderRadius: '50%',
                  background: 'var(--color-loss, #F43F5E)',
                }}
              />
              <span
                style={{
                  fontFamily: 'var(--font-mono)',
                  fontSize: '12px',
                  fontWeight: 700,
                  color: 'var(--color-loss, #F43F5E)',
                  letterSpacing: '0.08em',
                  textTransform: 'uppercase',
                }}
              >
                {this.props.fallbackTitle || 'PANEL RENDER FAULT — FAIL-CLOSED ISOLATION'}
              </span>
            </div>
            <button
              type="button"
              onClick={this.handleReload}
              style={{
                fontFamily: 'var(--font-mono)',
                fontSize: '12px',
                fontWeight: 600,
                padding: '6px 14px',
                background: 'var(--color-loss-bg, rgba(244, 63, 94, 0.12))',
                color: 'var(--color-loss, #F43F5E)',
                border: '1px solid var(--color-loss, #F43F5E)',
                borderRadius: 'var(--radius-xs, 2px)',
                cursor: 'pointer',
                letterSpacing: '0.04em',
                transition: 'background 120ms ease',
              }}
            >
              [ Reload Panel ]
            </button>
          </div>

          <p
            style={{
              fontSize: '13px',
              color: 'var(--color-ink-secondary)',
              lineHeight: 1.5,
              margin: '0 0 12px 0',
            }}
          >
            An unhandled runtime exception occurred within this panel. The Mechanical Fortress and global trading navigation remain fully active and fail-closed.
          </p>

          {this.state.error && (
            <pre
              style={{
                padding: '12px',
                background: 'var(--color-canvas, #121316)',
                border: '1px solid var(--token-border-default, #2E323D)',
                borderRadius: '2px',
                fontFamily: 'var(--font-mono)',
                fontSize: '11px',
                color: 'var(--color-loss, #F43F5E)',
                overflowX: 'auto',
                margin: 0,
                whiteSpace: 'pre-wrap',
                wordBreak: 'break-all',
              }}
            >
              {this.state.error.message || String(this.state.error)}
            </pre>
          )}
        </div>
      );
    }

    return this.props.children;
  }
}
