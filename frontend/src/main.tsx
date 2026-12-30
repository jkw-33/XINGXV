import { useCallback, useEffect, useMemo, useState } from "react";
import { createRoot } from "react-dom/client";
import { ApiError, api, type Account } from "./api";
import { RequestSequence } from "./requestSequence";
import Workspace from "./Workspace";
import { loadCampus, type Campus } from "./campus";
import "./styles.css";

function App() {
  const [account, setAccount] = useState<Account>();
  const [campus, setCampus] = useState<Campus>();
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [mode, setMode] = useState<"login" | "register">("login");
  const sequence = useMemo(() => new RequestSequence(), []);

  const connect = useCallback(async (authenticate = api.me) => {
    const token = sequence.next();
    setBusy(true);
    setError("");
    try {
      const {user} = await authenticate();
      if (!sequence.isCurrent(token)) return;
      if (user.user_id === account?.user_id && campus) {
        setAccount(user);
        return;
      }
      setCampus(undefined);
      setAccount(user);
      const data = await loadCampus(user.user_id);
      if (sequence.isCurrent(token)) setCampus(data);
    } catch (cause) {
      if (!sequence.isCurrent(token)) return;
      setCampus(undefined);
      if (cause instanceof ApiError && cause.status === 401) {
        setAccount(undefined);
        if (authenticate === api.me) return;
      }
      setError(cause instanceof Error ? cause.message : "连接失败，请重试");
    } finally {
      if (sequence.isCurrent(token)) setBusy(false);
    }
  }, [sequence, account?.user_id, campus]);

  useEffect(() => {
    if (!busy) return;
    // Initial session check is started once, subsequent checks are event-driven.
    void connect();
    return () => sequence.invalidate();
  }, [sequence]);

  useEffect(() => {
    if (busy) return;
    const recheck = () => void connect();
    window.addEventListener("focus", recheck);
    return () => window.removeEventListener("focus", recheck);
  }, [busy, connect]);

  async function logout() {
    sequence.invalidate();
    setBusy(true);
    setCampus(undefined);
    setError("");
    try {
      await api.logout();
      setAccount(undefined);
      setMode("login");
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 401) setAccount(undefined);
      else setError("退出未确认，请重试");
    } finally {
      setBusy(false);
    }
  }

  if (account && campus) return <Workspace key={account.user_id} loginName={account.login_name}
    campus={campus} onLogout={logout}/>;

  return <section className="wx-shell">
    <header className="wx-header"><strong className="wx-logo">XINGXV</strong>校园行程工作台</header>
    <div className="wx-split" data-open="true">
      <img src="/campus-map.svg" alt="校园导览图" style={{width:"100%",height:"100%",objectFit:"cover"}}/>
      <section className="wx-inspector">
        <div className="wx-content">
          {account ? <>
            <h2>{account.login_name}</h2>
            <p>{busy ? "正在连接工作台…" : "校园数据暂不可用"}</p>
            <button disabled={busy} onClick={()=>void connect()}>重新连接</button>
            <button disabled={busy} onClick={logout}>退出登录</button>
          </> : <form className="wx-content" onSubmit={event => {
            event.preventDefault();
            if (busy) return;
            const data = new FormData(event.currentTarget);
            void connect(() => api.authenticate(mode, String(data.get("username")), String(data.get("password"))));
          }}>
            <h2>{mode==="login" ? "登录工作台" : "注册账户"}</h2>
            <p>同一台电脑上的账户共享校园地图，各自保存行程。</p>
            <label>登录名<input name="username" autoComplete="username" minLength={3} maxLength={128} required/></label>
            <label>口令<input name="password" type="password" autoComplete={mode==="login"?"current-password":"new-password"} minLength={8} maxLength={256} required/></label>
            <p>登录名至少 3 个字符，口令至少 8 个字符。</p>
            <button type="submit" disabled={busy} className="wx-primary">{busy?"正在连接…":mode==="login"?"登录":"创建账户"}</button>
            <button type="button" disabled={busy} onClick={()=>{setMode(mode==="login"?"register":"login");setError("");}}>
              {mode==="login"?"还没有账户？注册":"已有账户？返回登录"}
            </button>
          </form>}
          {error && <p role="alert">{error}</p>}
        </div>
      </section>
    </div>
  </section>;
}

createRoot(document.getElementById("root")!).render(<App />);
