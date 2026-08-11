import { Component, type ErrorInfo, type ReactNode } from 'react';
import { TriangleAlert } from 'lucide-react';

interface Props {
  children: ReactNode;
}

interface State {
  error: Error | null;
}

/**
 * Keeps a render error inside the page instead of letting React unmount the
 * whole console and leave a blank screen.
 */
export default class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('页面渲染失败', error, info.componentStack);
  }

  render() {
    const { error } = this.state;
    if (!error) return this.props.children;

    return (
      <div className="glass-panel flex flex-col items-start gap-3 p-6">
        <div className="flex items-center gap-2 text-[13px] font-semibold text-status-failed">
          <TriangleAlert size={15} />
          页面渲染失败
        </div>
        <p className="text-[12px] leading-relaxed text-text-secondary">
          该页面的某个组件抛出了异常，其余功能仍可使用。请把下面的信息反馈给开发者。
        </p>
        <pre className="max-w-full overflow-x-auto rounded-[10px] border border-border-subtle bg-glass px-3 py-2 font-mono text-[11px] text-text-muted">
          {error.message}
        </pre>
        <button
          onClick={() => this.setState({ error: null })}
          className="rounded-[10px] border border-border-subtle bg-glass px-4 py-2 text-[12.5px] text-text-secondary transition-colors hover:border-accent-violet/40 hover:text-text-primary"
        >
          重试
        </button>
      </div>
    );
  }
}
