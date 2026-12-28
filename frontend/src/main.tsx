import { useCallback, useEffect, useMemo, useState } from "react";
import { createRoot } from "react-dom/client";
import { ApiError, api, type ModelConfig } from "./api";
import { RequestSequence } from "./requestSequence";
import "./styles.css";

type SessionState = { status: "development" | "signed-in"; displayName?: string };
type WorkspaceState = { spaceId: string; snapshotId: string; label: string };
type DraftState = { id: string | null; version: number };
type PlanState = { id: string | null; version: number };
type AppState = {
  session: SessionState;
  workspace: WorkspaceState;
  draft: DraftState;
  plan: PlanState;
  modelConfig: ModelConfig | null;
};
type HealthState = "checking" | "ready" | "offline";

type PanelProps = { eyebrow: string; title: string; children: React.ReactNode };

function Panel({ eyebrow, title, children }: PanelProps) {
  return (
    <section className="panel" aria-labelledby={`${title}-heading`}>
      <p className="eyebrow">{eyebrow}</p>
      <h2 id={`${title}-heading`}>{title}</h2>
      {children}
    </section>
  );
}

function SessionDialog({ onClose }: { onClose: () => void }) {
  const [mode, setMode] = useState<"login" | "register">("login");
  const [notice, setNotice] = useState("");
  const submit = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setNotice("认证接口尚未接通，本次仅保存表单演示，不会伪造登录成功。");
  };
  return (
    <div className="dialog-backdrop" role="presentation" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
      <div className="dialog" role="dialog" aria-modal="true" aria-labelledby="session-title">
        <div className="dialog-heading">
          <div><p className="eyebrow">开发占位</p><h2 id="session-title">{mode === "login" ? "登录工作台" : "注册账户"}</h2></div>
          <button className="icon-button" type="button" onClick={onClose} aria-label="关闭认证窗口">×</button>
        </div>
        <p className="muted">认证服务接通后，这里会调用 `/auth/{mode}`。现在不会发送凭据。</p>
        <form onSubmit={submit}>
          <label>登录名<input name="username" autoComplete="username" placeholder="示例：campus-user" required /></label>
          <label>口令<input name="password" type="password" autoComplete={mode === "login" ? "current-password" : "new-password"} placeholder="仅用于界面演示" required /></label>
          {notice && <p className="notice" role="status">{notice}</p>}
          <button className="primary-button" type="submit">{mode === "login" ? "继续" : "创建账户"}</button>
        </form>
        <button className="text-button" type="button" onClick={() => { setMode(mode === "login" ? "register" : "login"); setNotice(""); }}>
          {mode === "login" ? "还没有账户？注册占位" : "已有账户？返回登录"}
        </button>
      </div>
    </div>
  );
}

function HealthCard({ health, error }: { health: HealthState; error: string }) {
  const label = health === "ready" ? "API 已就绪" : health === "offline" ? "API 未就绪" : "正在检查 API";
  return <div className={`health-card ${health}`}><span className="health-dot" aria-hidden="true" /><div><strong>{label}</strong><p>{error || "本地健康检查会自动刷新"}</p></div></div>;
}

function ModelCard({ config, loading, error }: { config: ModelConfig | null; loading: boolean; error: string }) {
  return <Panel eyebrow="运行配置" title="模型服务">
    {loading ? <p className="muted">正在读取安全配置…</p> : config ? <dl className="metadata-list"><div><dt>提供商</dt><dd>{String(config.provider ?? "未返回")}</dd></div><div><dt>模型</dt><dd>{String(config.model ?? "未返回")}</dd></div><div><dt>密钥状态</dt><dd><span className="safe-badge">{config.key_configured === false ? "未配置" : "已配置"}</span></dd></div></dl> : <p className="error-text">{error}</p>}
    <p className="privacy-note">页面只展示安全元数据，永不展示密钥。</p>
  </Panel>;
}

function App() {
  const [appState] = useState<AppState>({
    session: { status: "development" },
    workspace: { spaceId: "campus", snapshotId: "campus-v1", label: "校园空间 · 默认快照" },
    draft: { id: null, version: 0 },
    plan: { id: null, version: 0 },
    modelConfig: null,
  });
  const [health, setHealth] = useState<HealthState>("checking");
  const [healthMessage, setHealthMessage] = useState("");
  const [modelConfig, setModelConfig] = useState<ModelConfig | null>(null);
  const [modelLoading, setModelLoading] = useState(true);
  const [modelError, setModelError] = useState("");
  const [sessionDialog, setSessionDialog] = useState(false);
  const sequence = useMemo(() => new RequestSequence(), []);

  const loadDiagnostics = useCallback(async () => {
    const request = sequence.next();
    setHealth("checking"); setModelLoading(true); setHealthMessage(""); setModelError("");
    const [healthResult, modelResult] = await Promise.allSettled([api.health(), api.modelConfig()]);
    if (!sequence.isCurrent(request)) return;
    if (healthResult.status === "fulfilled" && healthResult.value.status === "ok") {
      setHealth("ready");
    } else {
      setHealth("offline");
      setHealthMessage(healthResult.status === "rejected" && healthResult.reason instanceof ApiError ? healthResult.reason.message : "服务尚未就绪，请检查容器状态后重试。");
    }
    if (modelResult.status === "fulfilled") setModelConfig(modelResult.value);
    else setModelError(modelResult.reason instanceof ApiError ? modelResult.reason.message : "模型配置读取失败。");
    setModelLoading(false);
  }, [sequence]);

  useEffect(() => { void loadDiagnostics(); }, [loadDiagnostics]);

  return <div className="app-shell">
    <header className="topbar">
      <div className="brand-lockup"><span className="brand-mark" aria-hidden="true">X</span><div><strong>XINGXV</strong><span>桌面工作台</span></div></div>
      <div className="topbar-context"><span className="context-label">当前空间</span><strong>{appState.workspace.label}</strong><span className="dev-pill">开发状态</span></div>
      <div className="session-actions"><span className="session-status"><i aria-hidden="true" />尚未登录</span><button className="secondary-button" type="button" onClick={() => setSessionDialog(true)}>登录 / 注册</button></div>
    </header>
    <main className="workspace" aria-label="XINGXV 工作台">
      <aside className="sidebar"><div className="sidebar-heading"><p className="eyebrow">导航</p><h1>我的工作台</h1></div><nav aria-label="工作区导航"><a className="nav-item active" href="#overview"><span>⌂</span>总览</a><a className="nav-item" href="#map"><span>◇</span>地图空间</a><a className="nav-item" href="#draft"><span>✎</span>草稿</a><a className="nav-item" href="#timeline"><span>◷</span>时间轴</a><a className="nav-item" href="#memory"><span>▱</span>记忆</a><a className="nav-item" href="#plan"><span>↗</span>方案</a></nav><div className="sidebar-footer"><span className="health-mini-dot" />{health === "ready" ? "本地服务正常" : health === "checking" ? "检查服务中" : "等待本地服务"}</div></aside>
      <section className="content" id="overview"><div className="content-heading"><div><p className="eyebrow">工作台总览</p><h1>把想法整理成可确认的计划</h1><p className="lede">从空间快照开始，逐步完善草稿。每次变更都保留版本，便于回看与确认。</p></div><button className="secondary-button" type="button" onClick={() => void loadDiagnostics()}>重新检查</button></div>
        <HealthCard health={health} error={healthMessage} />
        <div className="dashboard-grid"><div className="column"><Panel eyebrow="当前空间" title="地图空间"><div className="map-placeholder" id="map"><span className="map-grid" aria-hidden="true" /><div><strong>校园地图区域</strong><p>这里将承载地点候选、开放规则和空间快照。当前仅展示边界，不接入在线地图。</p></div></div><div className="version-row"><span>快照</span><strong>{appState.workspace.snapshotId}</strong><span className="muted">只读基线</span></div></Panel><Panel eyebrow="输入与对话" title="草稿"><div id="draft" className="empty-state"><span className="empty-icon" aria-hidden="true">✎</span><div><strong>还没有草稿</strong><p>对话输入和结构化字段会在这里形成可确认的草稿版本。</p></div><span className="version-chip">v{appState.draft.version}</span></div></Panel><Panel eyebrow="可视化区域" title="时间轴"><div id="timeline" className="timeline-placeholder"><span>规划生成后，时间段和手动反馈会按版本排列。</span><div className="timeline-line"><i /><i /><i /></div></div></Panel></div><div className="column"><ModelCard config={modelConfig} loading={modelLoading} error={modelError} /><Panel eyebrow="长期偏好" title="记忆"><div id="memory" className="empty-state compact"><span className="empty-icon" aria-hidden="true">▱</span><div><strong>记忆由你确认</strong><p>候选记忆需要单独确认，不会从模型输出直接写入。</p></div></div></Panel><Panel eyebrow="结果与解释" title="方案"><div id="plan" className="empty-state compact"><span className="empty-icon" aria-hidden="true">↗</span><div><strong>等待确认后的规划</strong><p>方案、风险和解释会绑定草稿版本与空间快照。</p></div><span className="version-chip">v{appState.plan.version}</span></div></Panel></div></div>
      </section>
    </main>
    <footer className="app-footer"><span>XINGXV · 本地工作台基线</span><span>空间 {appState.workspace.spaceId} · 快照 {appState.workspace.snapshotId}</span></footer>
    {sessionDialog && <SessionDialog onClose={() => setSessionDialog(false)} />}
  </div>;
}

export default App;

createRoot(document.getElementById("root")!).render(<App />);
