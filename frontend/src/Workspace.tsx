import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import CampusMap from "./CampusMap";
import { api, type ModelConfig } from "./api";
import { buildRoute, clock, duration, initial, meals, meters, sample, Timeline,
  type Draft, type Place, type Route } from "./Route";
import { archiveDraft, confirmSaved, fields, loadCampus, replan, restoreDraft, save, type Campus, type Saved } from "./campus";
import { workspaceRequests } from "./workspaceRequests";
import Conversation from "./Conversation";
import Memories from "./Memories";
import "./styles.css";

type Props = { loginName: string; onLogout: () => void; campus: Campus };
type Panel = "个人记忆" | "历史版本" | "角色分镜" | "查找地点" | "节点详情" | "编辑草稿" | "中途重排" | "新建行程" | "估算依据" | "草稿检查器" | "数据与隐私" | "连接状态" | "模型设置";

const paths = {
  map: "M3 5l6-2 6 2 6-2v16l-6 2-6-2-6 2zM9 3v16M15 5v16",
  memory: "M12 21C-9 7 7-2 12 6C17-2 33 7 12 21Z",
  history: "M3 11a9 9 0 1 1 1 6M3 5v6h6M12 7v5l4 2",
  film: "M3 5h18v15H3zM3 10h18M5 5l3 5M12 5l3 5",
  edit: "M4 20h4L21 7l-4-4L4 16v4zM14 6l4 4",
  search: "M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zm5 12 6 6",
  play: "M6 4l13 8-13 8z", pause: "M7 5v14M17 5v14",
  swap: "M3 11a9 9 0 0 1 16-5l2 3M21 3v6h-6M21 13a9 9 0 0 1-16 5l-2-3M3 21v-6h6",
  settings: "M12 3v2M12 19v2M3 12h2M19 12h2M5.64 5.64l1.41 1.41M16.95 16.95l1.41 1.41M18.36 5.64l-1.41 1.41M7.05 16.95l-1.41 1.41M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z",
};
function Icon({name}: {name:keyof typeof paths}) {
  return <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.7" strokeLinejoin="round" strokeLinecap="round" aria-hidden="true"><path d={paths[name]}/></svg>;
}

function description(d: Draft) {
  return [d.day,d.midway ? "主教学楼续程" : "北门出发",d.start,d.lunch,d.minutes+" 分钟",d.parcel?"取件":"不取件",d.note || "无备注"];
}
function Changes({before, after}: {before: Draft; after: Draft}) {
  const old = description(before);
  const changes = description(after).map((s,i) => s === old[i] ? null :
    <p key={i}><del>{old[i]}</del> → <strong>{s}</strong></p>).filter(Boolean);
  return <div className="wx-changes">{changes.length ? changes : "各项安排一致"}</div>;
}

function Details({route, place, seek}: {route:Route; place:Place; seek:(time:number)=>void}) {
  const i = route.stops.findIndex(s => s.place === place);
  const stop = route.stops[i], next = route.stops[i+1];
  return <>
    <h3>{place.name}</h3>
    <p>{place.aliases.join(" / ") || "暂无别名"}</p>
    <p>单一到达点　({place.x}, {place.y})</p>
    {!stop ? <p className="wx-callout">未列入本页行程，没有预计到达时间。</p> : <>
      <div className="wx-callout">{clock(stop.arrive,true)} 到达　{stop.task}
        {i > 0 && <p>{clock(stop.begin,true)} – {clock(stop.leave,true)}</p>}</div>
      <h4>前一段</h4>
      {stop.leg ? <p>{route.stops[i-1].place.name} → {place.name}<br/>{meters(stop.leg.mm)} · {stop.leg.seconds} 秒</p> : <p>行程起点</p>}
      <h4>后一段</h4>
      {next?.leg ? <p>{place.name} → {next.place.name}<br/>{meters(next.leg.mm)} · {next.leg.seconds} 秒</p> : <p>行程终点</p>}
      <button className="wx-primary" onClick={() => seek(stop.cue)}>跳到本站</button>
    </>}
  </>;
}

function Editor({campus,current,midway,newTrip,note,apply,refresh,cancel,onDraftChange,canWrite}: {
  campus:Campus; current:Draft; midway:boolean; note:string;
  newTrip?:boolean;
  apply:(next:Campus)=>void; refresh:(next:Campus)=>void; cancel:()=>void;
  onDraftChange?:(next:Draft)=>void;
  canWrite?:()=>boolean;
}) {
  const {places,index,account} = campus;
  const [saved,setSaved] = useState<Saved|null>(()=>newTrip ? null : index.draft);
  const [pending,setPending] = useState(false);
  const [error,setError] = useState("");
  const [review,setReview] = useState<Saved>();
  const [locked,lock] = useState(!newTrip && (current.midway || !!index.feedback));
  const [confirmed,confirm] = useState(false);
  const [draft,set] = useState<Draft>(() => ({...current,
    midway, start:!newTrip && index.feedback && !current.midway ? clock(index.feedback.current_time) :
      midway===current.midway?current.start:midway?"11:30":initial.start,
    note:note.trim() || current.note,
  }));
  const update = (change: Partial<Draft>) => {
    if (Object.hasOwn(change, "lunch") && change.lunch !== draft.lunch) change.memoryId = undefined;
    const next={...draft,...change};
    set(next);onDraftChange?.(next);setReview(undefined);setError("");
  };
  async function submit() {
    if (pending || canWrite && !canWrite()) return;
    setPending(true);
    setError("");
    try {
      if (review) {
        await confirmSaved(account,review);
        if (canWrite && !canWrite()) return;
        apply(await loadCampus(account));
        return;
      }
      let base=saved;
      if (midway && base?.content.start!=="main-teaching-building") {
        base=await replan(campus,draft.start);
        setSaved(base);
        lock(true);
      }
      const document=await save(campus,draft,base);
      if (canWrite && !canWrite()) return;
      setSaved(document);
      set(fields(document,places));
      setReview(document);
      refresh(await loadCampus(account));
    } catch(e) {
      setError(e instanceof Error?e.message:"操作未完成，请重试");
    } finally {setPending(false);}
  }
  return <>
    {midway ? <p className="wx-callout">{locked?"已记录下课进度，从主教学楼继续。":"保存时会记录下课时间和位置。已完成的课程将锁定。"}</p> :
      <p>北门出发 · 主教学楼上课 10:00 – 11:30</p>}
    <label>行程日期<input type="date" disabled={pending||midway} value={draft.day} onChange={e=>update({day:e.target.value})}/></label>
    <label>{midway?"当前时间":"出发时间"}<input disabled={pending||locked} type="time" value={draft.start} onChange={e=>update({start:e.target.value})}/></label>
    <fieldset disabled={pending} style={{border:0,padding:0,margin:0}}>
    <div className="wx-pair">
      <label>午饭地点<select value={draft.lunch} onChange={e=>update({lunch:e.target.value})}>
        {meals.map(n=><option key={n}>{n}</option>)}</select></label>
      <label>停留时长<select value={draft.minutes} onChange={e=>update({minutes:Number(e.target.value)})}>
        {[20,30,45,60].map(n=><option key={n} value={n}>{n} 分钟</option>)}</select></label>
    </div>
    <label className="wx-check"><input type="checkbox" checked={draft.parcel} onChange={e=>update({parcel:e.target.checked})}/>快递站取件 · 可选 10 分钟</label>
    {midway && !locked && <label className="wx-check"><input type="checkbox" checked={confirmed}
      onChange={e=>confirm(e.target.checked)}/>确认已完成上课并位于主教学楼</label>}
    <label>行程备注<textarea rows={2} maxLength={200} value={draft.note} onChange={e=>update({note:e.target.value})}/></label>
    </fieldset>
    {draft.memoryId && <p>已采纳午饭地点偏好 · {draft.lunch}，手动更改地点可解除关联。</p>}
    <h4>变更预览</h4>
    <Changes before={current} after={draft}/>
    <p>午饭必做，11:30 后开始，13:00 前结束。{draft.parcel && "取件收益 1，可在时间不足时舍弃。"}</p>
    {review && <p className="wx-callout" role="status">已保存草稿 V{review.version} · {draft.day}　{draft.start} 出发。请核对以上安排后确认规划。</p>}
    {error && <p role="alert">{error}</p>}
    <div className="wx-pair wx-footer"><button disabled={pending} onClick={cancel}>返回地图</button>
      <button className="wx-primary" disabled={pending||!draft.day||!draft.start||(midway && !locked && !confirmed)}
        onClick={submit}>{pending?"处理中…":review?"确认并规划":midway&&!locked?"记录并重排":"保存草稿"}</button>
    </div>
  </>;
}

function M9Panel({campus,refresh,connection,setConnection}: {campus:Campus; refresh:(next:Campus)=>void; connection:string; setConnection:(next:string)=>void}) {
  const base=campus.index.draft;
  const unsupported=campus.draftCheck?.kind==="unsupported";
  const [mapping,setMapping]=useState(false);
  const [confirmed,setConfirmed]=useState(false);
  const [busy,setBusy]=useState(false);
  const [message,setMessage]=useState("");
  const [exportState,setExportState]=useState<"idle"|"running"|"done"|"failed">("idle");
  const [deleteState,setDeleteState]=useState<"idle"|"running"|"done"|"failed">("idle");
  const [archiveOperationId,setArchiveOperationId]=useState("");
  const [undoUntil,setUndoUntil]=useState(0);
  const mapped:Draft = { ...initial, note:base?.title ?? "", lunch:campus.places.find(p=>p.name.includes("食堂"))?.name ?? initial.lunch };
  async function convert() {
    if (!base || !confirmed || busy) return;
    setBusy(true); setMessage("");
    try {
      const saved=await save(campus,mapped,base);
      refresh(await loadCampus(campus.account));
      setMessage("已提交 campus-day 转换，请继续核对并确认规划。");
      setConfirmed(false); setMapping(false); void saved;
    } catch (e) {
      setMessage(e instanceof Error ? e.message : "转换未完成，原草稿仍保留。");
    } finally { setBusy(false); }
  }
  async function checkConnection() {
    setConnection("recovering"); setMessage("正在检查更新，当前编辑已保留。");
    try { const next=await loadCampus(campus.account); refresh(next); setConnection("connected"); setMessage("服务已恢复，已检查更新，未覆盖本地编辑。"); }
    catch (e) { setConnection(e instanceof Error && e.message.includes("超时") ? "timeout" : "disconnected"); setMessage(e instanceof Error ? e.message : "检查更新失败"); }
  }
  async function exportJson() {
    if (exportState==="running") return;
    setExportState("running"); setMessage("");
    try {
      const memories=await workspaceRequests(campus.account).list(new AbortController().signal);
      const payload={scope:"当前账号工作区",draft:base,versions:campus.versions.map(v=>({version:v.id,draft:v.draft})),memories:memories.records.map(m=>({memory_id:m.memory_id,memory_type:m.memory_type,value:m.value,scope:m.scope,status:m.status}))};
      const blob=new Blob([JSON.stringify(payload,null,2)],{type:"application/json"});
      const url=URL.createObjectURL(blob), link=document.createElement("a"); link.href=url; link.download="xingxv-workspace.json"; link.click(); URL.revokeObjectURL(url);
      setExportState("done"); setMessage("JSON 已完成导出，仅包含当前账号工作区范围。");
    } catch (e) { setExportState("failed"); setMessage(e instanceof Error ? e.message : "导出失败，未生成文件。"); }
  }
  async function remove() {
    if (!base || deleteState==="running") return;
    const operationId=crypto.randomUUID();
    setDeleteState("running"); setMessage(""); setArchiveOperationId(operationId);
    try { await archiveDraft(campus.account,base.draft_id,operationId); setDeleteState("done"); setUndoUntil(Date.now()+30000); setMessage("草稿已归档，30 秒内可撤销。"); }
    catch (e) { setDeleteState("failed"); setMessage(e instanceof Error ? e.message+"。服务端未确认归档，草稿仍保留。" : "归档失败，草稿仍保留。"); }
  }
  async function undo() {
    if (!base || !archiveOperationId || Date.now()>undoUntil) { setMessage("恢复窗口已过期，请重新创建草稿。"); return; }
    try { await restoreDraft(campus.account,base.draft_id,crypto.randomUUID(),archiveOperationId); refresh(await loadCampus(campus.account)); setDeleteState("idle"); setMessage("草稿已恢复。"); }
    catch (e) { setMessage(e instanceof Error ? e.message : "恢复失败，草稿仍保持归档。"); }
  }
  const checkStatus=unsupported ? "普通草稿" : "campus-day";
  return <div className="wx-m9">
    <div className="wx-m9-status" data-state={connection}><b>{connection==="connected"?"服务已连接":connection==="recovering"?"正在恢复":connection==="timeout"?"请求超时":"服务已断开"}</b><span>保留本地编辑 · 恢复后先检查更新</span></div>
    <section className="wx-m9-card"><small>草稿检查器 / 当前账号</small><h3>{unsupported?"这不是 campus-day":"当前草稿可用于 campus-day"}</h3>
      <p>类型　<strong>{checkStatus}</strong>　来源　<strong>{campus.draftCheck?.source ?? "接口草稿"}</strong></p>
      {unsupported ? <><p>缺少字段　<strong>{campus.draftCheck?.missing.join("、") || "space_type、place_id、route"}</strong></p><p className="wx-callout">校园路线、节点详情、播放和分镜已锁定。先展开字段映射，再进行二次确认。</p>
        <button className="wx-primary" onClick={()=>setMapping(v=>!v)} disabled={!base}>{mapping?"收起字段映射":"展开字段映射"}</button>
        {mapping && <div className="wx-mapping"><b>转换映射预览</b><p>start_time → earliest_start</p><p>午饭任务 → campus-day.tasks[].location_id</p><p>路线来源 → 当前校园快照 v{campus.snapshot.snapshot_version}</p><label className="wx-check"><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>我已核对字段映射，允许提交转换</label><button disabled={!confirmed||busy} onClick={()=>void convert()}>{busy?"转换中…":"二次确认并转换"}</button></div>}
      </> : <p className="wx-callout">非 campus-day 草稿会锁定校园路线、节点、播放和分镜。</p>}
      {message && <p role="status" className="wx-m9-message">{message}</p>}
    </section>
    <section className="wx-m9-card"><h3>数据与隐私</h3><p>数据去向　当前账号的草稿、已确认版本与记忆摘要。字段范围　日期、地点、任务、备注和记忆范围。保存时长　由账号会话与服务端版本保留策略决定。撤销路径　当前后端未提供草稿恢复接口，删除前请确认。</p>
      <button onClick={()=>void exportJson()} disabled={exportState==="running"}>{exportState==="running"?"导出中…":exportState==="done"?"已完成导出":"导出当前工作区 JSON"}</button><small>状态　{exportState==="failed"?"失败，未生成文件":exportState==="done"?"完成":"未开始"}</small>
      <button className="wx-danger" onClick={()=>void remove()} disabled={!base||deleteState==="running"}>{deleteState==="running"?"归档中…":"删除草稿与关联记忆"}</button>
      {deleteState==="done" && <button onClick={()=>void undo()}>撤销归档（30 秒）</button>}
    </section>
    <section className="wx-m9-card"><h3>连接状态</h3><p>{connection==="disconnected"?"连接断开，编辑内容继续保留在本地。":connection==="recovering"?"正在检查服务与版本。":connection==="timeout"?"请求超时，未覆盖本地编辑。":"恢复后会比较本地与服务器版本，发现冲突时并排查看后再写入。"}</p><button className="wx-primary" onClick={()=>void checkConnection()} disabled={connection==="recovering"}>检查更新</button></section>
  </div>;
}

function ModelSettings() {
  const [config,setConfig] = useState<ModelConfig>();
  const [loading,setLoading] = useState(true);
  const [error,setError] = useState("");
  const load = useCallback(async (signal?:AbortSignal) => {
    setLoading(true); setError("");
    try { setConfig(await api.modelConfig(signal)); }
    catch (e) { if (!(e instanceof DOMException && e.name === "AbortError")) setError(e instanceof Error ? e.message : "模型状态暂不可用"); }
    finally { if (!signal?.aborted) setLoading(false); }
  },[]);
  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  },[load]);
  const configured = !!config?.configured;
  return <div className="wx-model-settings">
    <div className="wx-model-status" data-state={loading ? "loading" : error ? "error" : configured ? "connected" : "local"} role="status">
      <span className="wx-model-dot" aria-hidden="true" />
      <div><strong>{loading ? "正在读取模型状态" : error ? "模型状态暂不可用" : configured ? "模型服务已连接" : "默认本地解析"}</strong>
        <small>{configured ? "仅在你打开一次性外发开关后使用模型" : "未配置模型，消息留在本地完成解析"}</small></div>
    </div>
    <div className="wx-model-section">
      <h3>模型设置</h3>
      <p>这里展示当前工作台可用的模型信息。模型密钥不会显示，也不会由此页面收集。</p>
      <dl className="wx-model-details">
        <div><dt>连接状态</dt><dd>{loading ? "读取中" : error ? "检查失败" : configured ? "已配置" : "未配置"}</dd></div>
        <div><dt>服务提供方</dt><dd>{config?.provider ?? "—"}</dd></div>
        <div><dt>对话模型</dt><dd>{configured ? config?.chat_model : "未启用"}</dd></div>
        <div><dt>向量模型</dt><dd>{configured ? config?.embedding_model : "未启用"}</dd></div>
        <div><dt>向量维度</dt><dd>{configured ? config?.embedding_dimensions : "—"}</dd></div>
      </dl>
      <button onClick={() => void load()} disabled={loading}>{loading ? "读取中…" : "刷新连接状态"}</button>
    </div>
    <div className="wx-model-section wx-model-note">
      <h3>默认解析与安全</h3>
      <p>未配置模型时，对话始终使用默认本地解析，不会要求你理解模型细节。打开对话页的一次性外发开关后，当前消息和必要的草稿摘要才会发送到已配置的模型服务。</p>
      <p>模型配置入口由部署环境提供。请在服务端完成配置后刷新本页，前端不会保存或展示访问密钥。</p>
    </div>
  </div>;
}

export default function Workspace(props: Props) {
  // Reset all ephemeral state on account or campus changes.
  return <Desk key={JSON.stringify([props.loginName,props.campus.places])} {...props}/>;
}

function Desk({loginName,onLogout,campus:original}:Props) {
  const [campus,setCampus] = useState(original);
  const [connection,setConnection] = useState("connected");
  const [draftOverride,setDraftOverride] = useState<Draft>();
  const {places,versions,index} = campus;
  const [compare,setCompare] = useState(0);
  const [viewed,view] = useState(0);
  const latest = versions.at(-1);
  const current = versions.find(v=>v.id===viewed) ?? latest ?? {id:0,draft:initial,route:null};
  const historical = !!latest && current.id !== latest.id;
  const previous = versions.find(v=>v.id===compare) ?? versions.at(-2) ?? current;
  const [detachedMemoryIds,setDetachedMemoryIds] = useState<Set<string>>(()=>new Set());
  const baseEditable = draftOverride ?? (index.draft && !campus.draftCheck ? fields(index.draft,places) : initial);
  const editable = baseEditable.memoryId && detachedMemoryIds.has(baseEditable.memoryId)
    ? {...baseEditable,memoryId:undefined} : baseEditable;
  const requests = useMemo(() => workspaceRequests(campus.account), [campus.account]);
  const unsat = !!current.id && !current.route;
  const route = useMemo(()=>{
    if (current.route) return current.route;
    if (!unsat) return buildRoute(places,initial);
    const place = places.find(p=>p.place_id===(current.draft.midway?"main-teaching-building":"north-gate"))!;
    return {mm:0,seconds:0,total:1,
      stops:[{place,arrive:0,begin:0,leave:0,task:"起点",kind:"起点",cue:0}],
      scenes:[{start:0,end:1,index:0,title:"时间冲突",from:0,to:0}]} as Route;
  },[places,current.route,unsat,current.draft.midway]);
  const [panel,setPanel] = useState<Panel | null>(null);
  const [collapsed,collapse] = useState(false);
  const [talk,setTalk] = useState(false);
  const [note,setNote] = useState("");
  const [query,search] = useState("");
  const [place,select] = useState<Place>();
  const [time,setTime] = useState(0);
  const [playing,play] = useState(false);
  const [speed,setSpeed] = useState(1);
  const [systemMotion,setSystem] = useState(()=>matchMedia("(prefers-reduced-motion: reduce)").matches);
  const [preference,toggle] = useState(false);
  const reduced = preference || systemMotion;
  const searchInput = useRef<HTMLInputElement>(null);
  const inspector = useRef<HTMLElement>(null);
  const opener = useRef<HTMLElement | null>(null);
  const home = useRef<HTMLButtonElement>(null);
  const writable = useRef(true);
  writable.current=!historical;
  const unsupported = campus.draftCheck?.kind === "unsupported";
  const total = typeof route === "string" ? 0 : route.total;
  const results = places.filter(p=>[p.name,...p.aliases].some(s=>s.toLowerCase().includes(query.trim().toLowerCase())));

  const seek = useCallback((value:number) => {play(false);setTime(value);},[]);
  const open = useCallback((next:Panel | null) => {
    if (historical && (next==="个人记忆" || next==="编辑草稿" || next==="中途重排" || next==="新建行程")) return;
    if (unsupported && next==="角色分镜") return;
    play(false);
    if (next && !inspector.current?.contains(document.activeElement)) opener.current = document.activeElement as HTMLElement;
    setPanel(next);
    if (next!=="节点详情") select(undefined);
    if (next==="查找地点") search("");
    if (!next) (opener.current?.isConnected ? opener.current : home.current)?.focus();
  },[historical,unsupported]);
  const focusPlace = useCallback((p:Place) => {select(p);open("节点详情");},[open]);
  function jump(cue:number) {open(null);seek(cue);}
  function change(next:Campus) {
    setCampus(next); setDraftOverride(undefined); setDetachedMemoryIds(new Set()); view(0); setCompare(0);
    setNote("");setTalk(false);collapse(false);
    jump(0);
  }
  function adoptMemory(next:Draft) {
    if (historical) return;
    setDraftOverride(next);
    setNote(next.note);
    setTalk(false);
    setPanel("编辑草稿");
  }
  function detachMemory(id:string) {
    if (historical) return;
    setDetachedMemoryIds(previous => {
      const next=new Set(previous); next.add(id); return next;
    });
    setDraftOverride(previous => previous?.memoryId===id ? {...previous,memoryId:undefined} : previous);
  }
  const togglePlay = useCallback(() => {
    if (!total) return;
    if (unsat || unsupported) return;
    if (time >= total) setTime(0);
    play(p=>!p);
  },[time,total,unsat,unsupported]);

  useLayoutEffect(()=>{
    if (panel==="查找地点") searchInput.current?.focus();
    else if (panel) inspector.current?.focus();
    if (inspector.current) inspector.current.scrollTop=0;
  },[panel,place]);
  useEffect(()=>{
    const offline=()=>setConnection("disconnected");
    const online=()=>setConnection("recovering");
    window.addEventListener("offline",offline); window.addEventListener("online",online);
    return ()=>{window.removeEventListener("offline",offline);window.removeEventListener("online",online);};
  },[]);
  useEffect(()=>{
    const media=matchMedia("(prefers-reduced-motion: reduce)");
    const sync=()=>setSystem(media.matches);
    const hide=()=>{if(document.hidden) play(false);};
    media.addEventListener("change",sync);
    document.addEventListener("visibilitychange",hide);
    return ()=>{media.removeEventListener("change",sync);document.removeEventListener("visibilitychange",hide);};
  },[]);
  useEffect(()=>{
    if (!playing) return;
    let frame=0, last=performance.now();
    if (reduced) {
      // Fewer visual changes while preserving the same playback rate and clock.
      const timer=window.setInterval(()=>setTime(t=>Math.min(total,t+speed*.75)),750);
      return ()=>window.clearInterval(timer);
    }
    function step(now:number) {
      const delta=Math.min(100,now-last)*speed/1000;
      last=now;
      setTime(t=>Math.min(total,t+delta));
      frame=requestAnimationFrame(step);
    }
    frame=requestAnimationFrame(step);
    return ()=>cancelAnimationFrame(frame);
  },[playing,speed,total,reduced]);
  useEffect(()=>{if(time>=total) play(false);},[time,total,unsat]);
  useEffect(()=>{
    writable.current=!historical;
    if (historical) { setPanel(null); setTalk(false); setDraftOverride(undefined); play(false); }
  },[historical]);
  useEffect(()=>{
    function key(e:KeyboardEvent) {
      if (e.key==="Escape" && panel) {open(null);return;}
      if (e.altKey||e.ctrlKey||e.metaKey||e.target instanceof HTMLInputElement ||
          e.target instanceof HTMLSelectElement||e.target instanceof HTMLTextAreaElement) return;
      if (e.key==="/") {open("查找地点");searchInput.current?.focus();}
      else if (e.key.toLowerCase()==="m") collapse(v=>!v);
      else if (e.key===" " && !(e.target instanceof HTMLButtonElement) && total) togglePlay();
      else return;
      e.preventDefault();
    }
    window.addEventListener("keydown",key);
    return ()=>window.removeEventListener("keydown",key);
  },[panel,open,togglePlay,total]);

  if (typeof route==="string") return <section className="wx-shell"><header className="wx-header">
    <strong>XINGXV</strong><span>{loginName}</span><button onClick={onLogout}>退出</button></header>
    <p role="status">{places.length?route:"暂无校园地点，等待空间数据。"}</p></section>;
  const frame = sample(route,time);
  const {scene,ended}=frame;
  const elapsed = time/total*100;
  const status = ended ? "预演结束" : playing ? scene.leg?"步行中":"停留中" : time===0?"待开始":"已暂停";
  const stop = route.stops[scene.index];
  const last = route.stops.at(-1)!;

  const nav = (title:Panel,icon:keyof typeof paths) =>
    <button disabled={(unsat && title==="角色分镜") || (unsupported && title==="角色分镜") || (historical && title==="个人记忆")}
      aria-pressed={panel===title}
      title={historical && title==="个人记忆" ? "历史版本只读，请回到当前版本" : unsupported && title==="角色分镜" ? "普通草稿已锁定校园分镜" : unsat && title==="角色分镜" ? "请先在编辑器解决时间冲突" : undefined}
      onClick={()=>open(panel===title?null:title)}><Icon name={icon}/>{title}</button>;
  return <section className="wx-shell" aria-label="校园路线工作区" data-reduced={reduced}>
    <header className="wx-header">
      <strong className="wx-logo"><svg width="36" height="38" viewBox="0 0 38 40" aria-hidden="true">
        <path d="M18 38Q-4 19 6 8Q17 -4 30 7Q42 19 18 38" fill="#097560"/>
        <path d="M18 7L21 15L30 18L21 21L18 29L15 21L7 18L15 15Z" fill="#f9ffcd"/>
        <circle cx="32" cy="6" r="4.6" fill="#fc8348" stroke="white" strokeWidth="2"/></svg>XINGXV</strong>
      <button ref={home} aria-pressed={!panel} onClick={()=>{open(null);collapse(false);setTalk(false);}}><Icon name="map"/>行程工作台</button>
      {nav("历史版本","history")}{nav("个人记忆","memory")}
      {nav("草稿检查器","edit")}{nav("数据与隐私","memory")}{nav("连接状态","swap")}{nav("模型设置","settings")}
      <span className="wx-example">{!current.id?"示例路线 · 未规划":current!==latest?"历史回看":"已确认 · V"+current.id}</span>
      {nav("角色分镜","film")}
      <button aria-pressed={reduced} disabled={systemMotion} onClick={()=>{play(false);toggle(!preference);}}>
        {systemMotion?"系统已减少动态":"减少动态"}</button>
      <strong className="wx-account" title={loginName}>{loginName}</strong><button onClick={onLogout}>退出</button>
    </header>
    <div className="wx-body" data-collapsed={collapsed}>
      <aside className="wx-rail" aria-label="路线时间轴">
        <div className="wx-rail-top">
          {!collapsed && <span>ROUTE　/　M2-002</span>}
          <button aria-expanded={!collapsed} title="切换路线栏 (M)" aria-label={collapsed?"展开路线栏":"收起路线栏"}
            onClick={()=>collapse(!collapsed)}>{collapsed?"›":"‹"}</button>
        </div>
        {!collapsed && <>
          <div className="wx-pair wx-switch">
            <button aria-pressed={!talk} onClick={()=>setTalk(false)}>行程</button>
            <button disabled={historical} aria-pressed={talk} onClick={()=>setTalk(true)}>对话</button>
          </div>
          <div className="wx-list">
            {talk ? <>
              <h3>行程对话</h3>
              <Conversation campus={campus} draft={editable} requests={requests}
                adopt={next=>{setDraftOverride(next);setNote(next.note);setTalk(false);setPanel("编辑草稿");}}
              />
            </> : <>
              {unsupported && <div className="wx-state wx-m9-lock"><b>路线已锁定</b>普通草稿缺少校园字段，请先打开草稿检查器转换。</div>}
              <div className="wx-row wx-date"><h1>{current.draft.day.slice(5).replace("-","月")}日</h1>
                <button onClick={()=>open("历史版本")}>{current.id?"版本 V"+current.id:"示例"} ﹀</button></div>
              {unsat?<p role="alert">时间冲突，未生成路线。请提前出发或缩短午饭时间。</p>:<>
              <div className="wx-state"><b>{status}</b>{ended?last.place.name:scene.title}</div>
              <div className="wx-total"><div className="wx-row">
                <strong>{current.draft.midway?"剩余行程":"推荐行程"}</strong>
                <button aria-label="估算依据" onClick={()=>open("估算依据")}>估算依据 ›</button></div>
                <b>{(route.mm/1e6).toFixed(2)}</b> km　/　<b>{Math.floor(route.seconds/60)}</b> 分 {route.seconds%60} 秒
              </div>
              <div className="wx-row"><strong>时间轴</strong><small>{route.stops.length} 个地点 · 13:00 前结束</small></div>
              <Timeline route={route} scene={scene} locked={unsupported} onStop={(i,cue)=>{seek(cue);focusPlace(route.stops[i].place);}}/>
              {current.draft.parcel && !route.stops.some(s=>s.place.place_id==="parcel-station") && <p>时间不足，未安排可选取件。</p>}
              </>}
              {editable.memoryId && <p>关联记忆 · 午饭地点偏好</p>}
              {current.draft.note && <p>备注 · {current.draft.note}</p>}
            </>}
          </div>
          {current.id && current!==latest ? <button onClick={()=>{view(0);jump(0);}}>回到当前版本</button> :
            index.draft?.status==="editing" && <button onClick={()=>open("编辑草稿")}>继续草稿 V{index.draft.version}</button>}
          <button disabled={historical||unsupported} onClick={()=>open("新建行程")}>新建行程</button>
          <div className="wx-pair wx-actions">
            <button disabled={historical||unsupported} onClick={()=>open("编辑草稿")}><Icon name="edit"/>编辑草稿</button>
            <button className="wx-primary" disabled={historical||unsupported||!latest?.route||editable.midway||index.draft?.status!=="confirmed"} onClick={()=>open("中途重排")}><Icon name="swap"/>中途重排</button>
          </div>
        </>}
      </aside>
      <div className="wx-stage">
        <div className="wx-toolbar">
          <button aria-label="查找地点" aria-expanded={panel==="查找地点"} onClick={()=>open(panel==="查找地点"?null:"查找地点")}><Icon name="search"/>查找地点 <kbd>/</kbd></button>
          <small>空格 播放　 M 路线栏　 Esc 返回</small>
          <span>步行估算 · 非实时定位</span>
        </div>
        <div className="wx-split" data-open={!!panel} data-locked={unsupported}>
          <CampusMap places={places} route={route} frame={frame} playing={playing} reduced={reduced}
            focus={place} locked={unsupported} onSelect={focusPlace}/>
          {panel && <aside className="wx-inspector" tabIndex={-1} aria-label={panel} ref={inspector}>
            <div className="wx-row wx-title"><h2>{panel}</h2><button aria-label="关闭检查器" onClick={()=>open(null)}>×</button></div>
            <div key={panel} className="wx-content" data-editor={panel==="编辑草稿"||panel==="中途重排"}>
              {panel==="查找地点" && <>
                <input type="search" aria-label="搜索地点或别名" placeholder="地点名称或别名" ref={searchInput} value={query}
                  onChange={e=>search(e.target.value)} onKeyDown={e=>{if(e.key==="Enter"&&results.length)focusPlace(results[0]);}}/>
                <p role="status">{results.length ? results.length+" 个地点" : "没有匹配地点，请换个名称或别名。"}</p>
                {results.map(p=><button className="wx-result" key={p.place_id} onClick={()=>focusPlace(p)}>
                  <strong>{p.name}</strong><small>{p.aliases.join(" / ")}</small></button>)}
              </>}
              {(panel==="草稿检查器"||panel==="数据与隐私"||panel==="连接状态") && <M9Panel campus={campus} refresh={next=>{setCampus(next);setDraftOverride(undefined);}} connection={connection} setConnection={setConnection}/>}
              {panel==="模型设置" && <ModelSettings/>}
              {panel==="节点详情" && place && <>
                <Details route={route} place={place} seek={jump}/>
                <button className="wx-block" onClick={()=>open(null)}>返回当前路线</button>
              </>}
              {panel==="估算依据" && <>
                <h3>北门 → 主教学楼</h3><p className="wx-callout">200 米 · 120 秒</p>
                <p>步速 100 米/分。校园快照 v{campus.snapshot.snapshot_version}，按路段累计，开放与通行仅为样例设定。</p>
                {route.stops.map(s=>s.leg && <p key={s.place.place_id}>至 {s.place.name}　{meters(s.leg.mm)} · {s.leg.seconds} 秒</p>)}
                <p>预演压缩步行与停留时长，时间轴显示估算时刻。关联备注不影响路程。</p>
              </>}
              {panel==="个人记忆" && !historical && <Memories requests={requests} places={places} draft={editable}
                adopt={adoptMemory} detach={detachMemory} lock={()=>{}}/>}
              {panel==="历史版本" && <>
                <p>{latest?"最新 V"+latest.id+" · 最近 20 版":"暂无已确认计划"}</p>
                {versions.slice().reverse().map(v=><button key={v.id} className="wx-result" aria-pressed={previous===v}
                  onClick={()=>setCompare(v.id)}><strong>V{v.id}　{v.draft.lunch}</strong>
                  <small>{v.draft.start} · {v.draft.parcel?"取件":"不取件"}</small></button>)}
                {latest && <><h4>V{previous.id} → V{latest.id}</h4>
                <Changes before={previous.draft} after={latest.draft}/>
                <button onClick={()=>{view(previous.id);jump(0);}}>回看 V{previous.id}</button>
                <button className="wx-primary" onClick={()=>{view(0);jump(0);}}>回到当前版本</button></>}
              </>}
              {panel==="角色分镜" && <>
                {unsat ? <>
                  <p role="alert">当前草稿没有可行路线，已关闭预演和分镜。请先返回编辑器解决时间冲突。</p>
                  <button className="wx-primary" onClick={()=>open("编辑草稿")}>返回编辑草稿</button>
                </> : <>
                  <p>选择镜头，定位到同一条路线的步行或停留起点。</p>
                  {route.scenes.map(s=><button key={s.start} className="wx-scene" aria-pressed={scene===s}
                    onClick={()=>seek(s.start)}><img alt="" width="46" height="52"
                      src={reduced?"/fox.svg?still":s.leg?"/fox.svg?pose=walk#walk":"/fox.svg?pose=idle#idle"}/>
                    <span>{s.title}<small>{clock(s.from,true)} · {s.leg?"步行":"停留"}</small></span></button>)}
                  <button className="wx-block" onClick={()=>open(null)}>返回当前路线</button>
                </>}
              </>}
              {(panel==="编辑草稿"||panel==="中途重排"||panel==="新建行程") && !historical && <Editor campus={campus}
                current={panel==="新建行程"?initial:editable} midway={panel==="中途重排"||(panel!=="新建行程"&&(editable.midway||!!index.feedback))} newTrip={panel==="新建行程"}
                note={panel==="新建行程"?"":note}
                onDraftChange={panel==="新建行程"||panel==="中途重排"?undefined:next=>{setDraftOverride(next);setNote(next.note);}}
                canWrite={()=>writable.current}
                refresh={next=>{setCampus(next);setDraftOverride(undefined);setNote("");}} cancel={async()=>{
                  try {setDraftOverride(undefined);setCampus(await loadCampus(campus.account));jump(0);}
                  catch {open(null);}
                }} apply={change}/>}
            </div>
          </aside>}
        </div>
        <div className="wx-bottom" hidden={unsat||unsupported} style={(unsat||unsupported)?{display:"none"}:undefined}>
          <div className="wx-row wx-key"><span>已预演</span><span>待预演</span><span>停留点</span>
            <small>分段压缩播放 · 不更新实际进度</small></div>
          <div className="wx-player">
            <button className="wx-primary" aria-label={playing?"暂停预演":"播放预演"} onClick={togglePlay}>
              <Icon name={playing?"pause":"play"}/></button>
            <div className="wx-progress">
              <strong>{clock(frame.now,true)}　{ended?"预演结束 · "+last.place.name:scene.title}</strong>
              <div className="wx-track">
                <div style={{width:elapsed+"%"}}/>
                {route.stops.map(s=><i key={s.place.place_id} style={{left:s.cue/total*100+"%"}}/>)}
                <input type="range" min="0" max="100" step="0.01" value={elapsed} aria-label="路线预演进度"
                  aria-valuetext={clock(frame.now,true)+" "+stop.place.name} onPointerDown={()=>play(false)}
                  onChange={e=>seek(Number(e.target.value)/100*total)} onKeyDown={e=>{
                    if(e.key==="ArrowRight"||e.key==="ArrowLeft"){
                      e.preventDefault();seek(Math.min(total,Math.max(0,time+(e.key==="ArrowRight"?1:-1))));
                    }
                  }}/>
              </div>
              <div className="wx-row"><small>{current.draft.start}　{route.stops[0].place.name}</small>
                <small>{clock(last.leave,true)}　{last.place.name}</small></div>
            </div>
            <select aria-label="预演倍速" value={speed} onChange={e=>setSpeed(Number(e.target.value))}>
              {[.5,1,2,4].map(n=><option key={n} value={n}>{n}×</option>)}</select>
          </div>
        </div>
      </div>
    </div>
  </section>;
}
