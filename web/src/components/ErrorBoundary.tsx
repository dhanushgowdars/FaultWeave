import { Component, type ReactNode } from "react";

/** A page error shows a clear message, never a blank page. */
export class ErrorBoundary extends Component<{ children: ReactNode }, { message: string | null }> {
  state = { message: null as string | null };

  static getDerivedStateFromError(error: unknown) {
    return { message: error instanceof Error ? error.message : "Unknown page error" };
  }

  render() {
    if (this.state.message === null) return this.props.children;
    return (
      <div className="empty-state" role="alert">
        <h2>This page could not be shown</h2>
        <p>Your case is saved on the server. Reload the page to open it again.</p>
        <button className="button primary" onClick={() => window.location.reload()}>Reload the page</button>
        <details className="technical"><summary>Technical details</summary><code>{this.state.message}</code></details>
      </div>
    );
  }
}
