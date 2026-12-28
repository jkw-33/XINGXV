import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";

function Diagnostics() {
  const [message, setMessage] = useState("正在检查本地服务…");

  useEffect(() => {
    fetch("/api/v1/health", { signal: AbortSignal.timeout(8000), cache: "no-store" })
      .then(async (response) => {
        if (!response.ok || (await response.json()).status !== "ok") throw new Error();
        setMessage("API、数据库、向量扩展和默认校园记录均已就绪。");
      })
      .catch(() => setMessage("服务尚未就绪。请检查容器状态后刷新。"));
  }, []);

  return (
    <>
      <h1>XINGXV · 本地运行检查</h1>
      <p role="status">{message}</p>
      <p>当前版本仅供检查部署。账户与行程规划功能尚未开放。</p>
    </>
  );
}

createRoot(document.getElementById("root")!).render(<Diagnostics />);
