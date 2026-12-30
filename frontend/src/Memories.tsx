import { useEffect, useRef, useState } from "react";
import type { Draft, Place } from "./Route";
import { failure, type Action, type Candidate, type Matches, type Memory, type Requests } from "./workspaceRequests";

const labels = {confirm:"确认",reject:"拒绝",disable:"停用",delete:"删除",embed:"生成向量"};
const success = {confirm:"偏好已生效",reject:"已拒绝候选",disable:"记忆已停用",delete:"记忆已删除",embed:"向量已生成"};
type Selection = {item:Memory; action:"disable"|"delete"|"embed"};
type List = Awaited<ReturnType<Requests["list"]>>;

export default function Memories({requests,places,draft,adopt,detach,lock}:{
  requests:Requests; places:Place[]; draft:Draft; adopt:(next:Draft)=>void;
  detach:(id:string)=>void; lock:(pending:boolean)=>void;
}) {
  const [list,setList]=useState<List>();
  const [matches,setMatches]=useState<Matches>();
  const [query,setQuery]=useState("");
  const [semantic,setSemantic]=useState(false);
  const [meal,setMeal]=useState("");
  const [note,setNote]=useState("");
  const [pending,setPending]=useState(false);
  const [notice,setNotice]=useState("");
  const [error,setError]=useState("");
  const [retry,setRetry]=useState<"list"|"search"|"write">();
  const [decision,choose]=useState<Selection>();
  const active=useRef<AbortController|null>(null);
  const lastWrite=useRef<()=>void>(()=>{});
  const status=useRef<HTMLDivElement>(null);
  const canteens=places.filter(p=>/^canteen-[123]$/.test(p.place_id)).sort((a,b)=>a.place_id.localeCompare(b.place_id));
  const target=(m:Memory|Candidate)=> m.entity_key==="lunch" && m.memory_type==="place_preference" &&
    (!m.space_id||m.space_id==="campus") ? canteens.find(p=>p.place_id===m.value.place_id) : undefined;
  const describe=(m:Memory|Candidate)=> target(m)?.name ? "午饭 · "+target(m)!.name :
    typeof m.value.text==="string" ? m.value.text : m.entity_key+" · "+JSON.stringify(m.value);
  const records=matches?.items ?? list?.records ?? [];

  async function run(kind:"list"|"search"|"write",job:(signal:AbortSignal)=>Promise<void>) {
    if (active.current) return;
    const controller=new AbortController();
    active.current=controller;
    setError("");setNotice("");setRetry(undefined);setPending(true);
    if (kind==="write") lock(true);
    try {
      await job(controller.signal);
    } catch(e) {
      if (!controller.signal.aborted) {setError(failure(e));setRetry(kind);}
    } finally {
      if (!controller.signal.aborted) {
        active.current=null;
        setPending(false);
        if (kind==="write") lock(false);
      }
    }
  }
  async function refresh(signal:AbortSignal) {
    const result=await requests.list(signal);
    if (!signal.aborted) {setList(result);setMatches(undefined);choose(undefined);}
  }
  useEffect(()=>{
    void run("list",refresh);
    return ()=>{active.current?.abort();active.current=null;};
  },[requests]);
  useEffect(()=>{
    if (error||notice) status.current?.scrollIntoView({block:"nearest"});
  },[error,notice]);
  function search() {
    setSemantic(false);choose(undefined);setMatches(undefined);
    void run("search",async signal=>{
      const result=await requests.search(query.trim(),semantic,signal);
      if (!signal.aborted) setMatches(result);
    });
  }
  function mutate(item?:Candidate|Memory,action?:Action) {
    lastWrite.current=()=>mutate(item,action);
    void run("write",async signal=>{
      if (item && action) await requests.decide(item,action);
      else await requests.create(meal,note.trim());
      if (signal.aborted) return;
      if (item && "memory_id" in item && (action==="disable"||action==="delete")) detach(item.memory_id);
      if (!item) {setNote("");setMeal("");}
      choose(undefined);setMatches(undefined);setList(undefined);
      setNotice(action?success[action]:"候选已创建，请核对后再确认。");
      try {await refresh(signal);}
      catch(e) {if (!signal.aborted) {setError("列表刷新失败。"+failure(e));setRetry("list");}}
    });
  }
  return <fieldset className="wx-memory" disabled={pending}>
    <div ref={status} className="wx-response">
      {pending && <p role="status">处理中…</p>}
      {notice && <p role="status">{notice}</p>}
      {error && <p role="alert">{error}</p>}
      {retry==="list" && <button onClick={()=>run("list",refresh)}>重新加载</button>}
      {retry==="write" && <button onClick={()=>lastWrite.current()}>重试原操作</button>}
    </div>
    <form className="wx-stack" onSubmit={e=>{e.preventDefault();search();}}>
      <label>搜索有效记忆<input type="search" maxLength={500} value={query} placeholder="输入关键词"
        onChange={e=>{setQuery(e.target.value);setMatches(undefined);setSemantic(false);}}/></label>
      <label className="wx-check"><input type="checkbox" checked={semantic} onChange={e=>setSemantic(e.target.checked)}/>
        仅本次将查询发给硅基流动做语义搜索，可能收费</label>
      <div className="wx-pair">
        <button className="wx-primary" disabled={!query.trim()}>{semantic?"语义搜索":retry==="search"?"重试搜索":"搜索记忆"}</button>
        <button type="button" onClick={()=>{setQuery("");setSemantic(false);run("list",refresh);}}>刷新全部</button>
      </div>
    </form>
    {matches && <p role="status" className="wx-callout">找到 {records.length} 条有效记忆 · {{
      disabled:"关键词搜索",available:"已使用语义搜索",not_configured:"未配置模型，仅显示关键词结果",
      unavailable:"语义服务不可用，仅显示关键词结果",
    }[matches.vector_search] ?? "请核对搜索结果"}</p>}
    {!matches && list && <>
      <details className="wx-new">
        <summary>＋ 新建候选</summary>
        <form className="wx-stack" onSubmit={e=>{e.preventDefault();mutate();}}>
          <label>偏好类型<select value={meal} onChange={e=>setMeal(e.target.value)}>
            <option value="">文字偏好</option>
            {canteens.map(p=><option key={p.place_id} value={p.place_id}>午饭 · {p.name}</option>)}
          </select></label>
          {!meal && <label>偏好内容<textarea rows={2} maxLength={200} value={note} onChange={e=>setNote(e.target.value)}/></label>}
          <button disabled={!meal&&!note.trim()}>提交候选</button>
        </form>
      </details>
      <h4>待确认 · {list.pending.length}</h4>
      {list.pending.map(item=>{
        const conflict=target(item) && list.records.some(m=>m.status==="active" && target(m) && m.space_id===item.space_id &&
          JSON.stringify(m.scope)===JSON.stringify(item.scope));
        return <section key={item.candidate_id} className="wx-review">
          <strong>{describe(item)}</strong>
          {conflict && <p>请先在下方停用冲突偏好，再确认此候选。</p>}
          <div className="wx-pair"><button disabled={!!conflict} onClick={()=>mutate(item,"confirm")}>确认候选</button>
            <button onClick={()=>mutate(item,"reject")}>拒绝候选</button></div>
        </section>;
      })}
      <h4>个人记忆 · {records.length}</h4>
      {!records.length && <p>暂无记忆。新建候选后，需要单独确认才能生效。</p>}
    </>}
    {records.map(item=>{
      const active=item.status==="active";
      const place=target(item);
      const selected=decision?.item.memory_id===item.memory_id ? decision.action : null;
      return <section key={item.memory_id} className="wx-review">
        <strong>{describe(item)}</strong>
        <small>{active?"有效":"已停用"}{item.similarity!=null && " · 相似度 "+Math.round(item.similarity*100)+"%"}</small>
        {active && place && <>
          <p>采纳后午饭地点　{draft.lunch} → {place.name}</p>
          <button className="wx-primary" onClick={()=>adopt({...draft,lunch:place.name,memoryId:item.memory_id})}>采纳到草稿</button>
        </>}
        {selected ? <>
          <p>{selected==="embed"?"将此条记忆的内容和适用范围发送至硅基流动，可能收费。":
            selected==="delete"?"删除后将不能再使用此条记忆。":"停用后将不再推荐此条记忆。"}</p>
          <div className="wx-pair"><button onClick={()=>choose(undefined)}>取消</button>
            <button className="wx-primary" onClick={()=>mutate(item,selected)}>确认{labels[selected]}</button></div>
        </> : <div className="wx-inline">
          {active && <button onClick={()=>choose({item,action:"embed"})}>生成向量</button>}
          {active && <button onClick={()=>choose({item,action:"disable"})}>停用</button>}
          <button onClick={()=>choose({item,action:"delete"})}>删除</button>
        </div>}
      </section>;
    })}
  </fieldset>;
}
