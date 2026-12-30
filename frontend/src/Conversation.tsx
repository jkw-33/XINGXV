import { useEffect, useRef, useState } from "react";
import { clock, type Draft, type Place } from "./Route";
import type { Campus } from "./campus";
import { failure, type Intent, type Proposal, type Requests } from "./workspaceRequests";

type Edit = { label:string; before:string; after:string; patch:Partial<Draft> };
const missing:Record<string,string> = {
  location:"午饭地点", intent:"具体安排", day:"日期", start:"起点", earliest_start:"出发时间",
  duration_seconds:"午饭时长", parcel:"是否取件", max_detour_seconds:"最大绕行时间",
};

// Apply only template fields, never spread model-provided keys into a draft.
function review(p:Proposal, d:Draft, places:Place[]):Edit|string {
  const {action,path,value}=p;
  if (action==="set" && path==="content.day" && typeof value==="string" && /^\d{4}-\d{2}-\d{2}$/.test(value)
    && Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0,10)===value) {
    if (d.midway) return "重排时日期已锁定";
    return {label:"日期",before:d.day,after:value,patch:{day:value}};
  }
  if (action==="set" && path==="content.earliest_start" && typeof value==="number" && value>=0 && value<86400 && value%60===0) {
    if (d.midway) return "重排时当前位置和时间需手动核对";
    return {label:"出发时间",before:d.start,after:clock(value),patch:{start:clock(value)}};
  }
  if (action==="set" && path==="content.start") return "本行程起点固定为"+(d.midway?"主教学楼":"北门");
  const parcel = (enabled:boolean):Edit => ({
    label:"快递站取件",before:d.parcel?"取件 10 分钟":"不取件",
    after:enabled?"取件 10 分钟":"不取件",patch:{parcel:enabled},
  });
  if (action==="remove_task" && path==="content.tasks" && value==="parcel") return parcel(false);
  if (action==="add_task" && path==="content.tasks" && value && typeof value==="object") {
    const t=value as Record<string,unknown>;
    if (t.task_id==="parcel" && t.location_id==="parcel-station" && t.duration_seconds===600 && t.kind==="optional") return parcel(true);
    const meal=places.find(v=>v.place_id===t.location_id && /^canteen-[123]$/.test(v.place_id));
    if (t.task_id==="lunch" && t.kind==="required" && meal && typeof t.duration_seconds==="number"
      && [1200,1800,2700,3600].includes(t.duration_seconds)) {
      const minutes=t.duration_seconds/60;
      return {label:"午饭",before:d.lunch+" · "+d.minutes+" 分钟",after:meal.name+" · "+minutes+" 分钟",
        patch:{lunch:meal.name,minutes,memoryId:d.lunch===meal.name?d.memoryId:undefined}};
    }
  }
  return "校园模板不支持此项，请在编辑器中核对。";
}

export default function Conversation({campus,draft,requests,adopt}:{
  campus:Campus; draft:Draft; requests:Requests; adopt:(draft:Draft)=>void;
}) {
  const saved=campus.index.draft;
  const [message,setMessage]=useState("");
  const [consent,setConsent]=useState(false);
  const [result,setResult]=useState<Intent>();
  const [resultDraftKey,setResultDraftKey]=useState("");
  const [checked,setChecked]=useState<number[]>([]);
  const [error,setError]=useState("");
  const [pending,setPending]=useState(false);
  const active=useRef<AbortController|null>(null);
  const draftKey=JSON.stringify([draft.day,draft.start,draft.lunch,draft.minutes,draft.parcel,draft.note,draft.midway,draft.memoryId]);
  const latestDraftKey=useRef(draftKey);
  const modelConfigured = campus.model !== "未配置" && campus.model !== "暂不可用";
  useEffect(()=>{latestDraftKey.current=draftKey;},[draftKey]);
  useEffect(()=>()=>active.current?.abort(),[]);
  async function submit() {
    if (active.current || !message.trim()) return;
    const controller=new AbortController();
    active.current=controller;
    const requestDraftKey=draftKey;
    setPending(true);setResult(undefined);setResultDraftKey("");setError("");setChecked([]);setConsent(false);
    try {
      const data=await requests.intent(message.trim(),saved,consent,controller.signal);
      if (controller.signal.aborted) return;
      if (requestDraftKey!==latestDraftKey.current) {
        setError("草稿已被手动编辑，请基于当前草稿重新解析。");
      } else if (data.snapshot_id!==campus.snapshot.snapshot_id || data.draft?.draft_id!==saved?.draft_id ||
          data.draft?.version!==saved?.version) {
        setError("草稿或快照已变化，请刷新后重新解析。");
      } else { setResult(data); setResultDraftKey(requestDraftKey); }
    } catch (e) {
      if (!controller.signal.aborted) setError(failure(e));
    } finally {
      active.current=null;
      if (!controller.signal.aborted) setPending(false);
    }
  }
  const edits=result?.proposals.map(p=>review(p,draft,campus.places)) ?? [];
  const staleResult=!!result && resultDraftKey!==draftKey;
  const candidates=result?.entities.flatMap(e=>e.candidates??[]).map(c=>
    campus.places.find(p=>p.place_id===c.location_id)?.name).filter(Boolean);
  function accept() {
    if (staleResult) return;
    const next={...draft};
    edits.forEach((edit,i)=>{if (checked.includes(i) && typeof edit!=="string") Object.assign(next,edit.patch);});
    adopt(next);
  }
  return <>
    <div className="wx-resolver-status" data-mode={consent && modelConfigured ? "model" : "local"} role="status">
      <strong>解析方式</strong>
      <span>{consent && modelConfigured ? "本次外发至已配置模型" : "默认本地解析"}</span>
      <small>{consent && modelConfigured ? "仅当前消息外发，完成后自动恢复本地解析" : "消息留在本地，不需要配置模型"}</small>
    </div>
    <label>想怎样调整行程？
      <textarea maxLength={4000} rows={3} disabled={pending} value={message}
        placeholder="例如，明天 09:45 出发，午饭去一食堂，不取件"
        onChange={e=>{setMessage(e.target.value);setResult(undefined);setChecked([]);setConsent(false);setError("");}}/>
    </label>
    <label className="wx-check"><input type="checkbox" checked={consent} disabled={pending||!modelConfigured}
      onChange={e=>setConsent(e.target.checked)}/>仅本次打开模型外发{!modelConfigured && "（未配置，保持本地解析）"}</label>
    <button className="wx-primary" disabled={pending||!message.trim()} onClick={submit}>
      {pending?"正在解析…":consent?"发送至硅基流动":error?"本地重试":"本地解析"}</button>
    {error && <p role="alert">{error}</p>}
    {result && <>
      {staleResult && <p role="alert">草稿已手动变化，这份提案已过期。请重新解析后再复核。</p>}
      {candidates?.length ? <p>地点候选 · {candidates.join("、")}</p>:null}
      {result.missing_fields.length>0 && <p className="wx-callout">请补充或核对 {result.missing_fields.map(k=>missing[k]??k).join("、")}</p>}
      <h3>{edits.length ? "逐项复核" : "没有可采纳的变更"}</h3>
      {edits.map((edit,i)=><div key={i} className="wx-review">
        {typeof edit==="string" ? <p>{edit}</p> :
          <label className="wx-check">
            <input type="checkbox" disabled={edit.before===edit.after} checked={checked.includes(i)}
              onChange={e=>setChecked(e.target.checked?[...checked,i]:checked.filter(v=>v!==i))}/>
            <span>{edit.label}　{edit.before===edit.after?"保持 "+edit.before:<><del>{edit.before}</del> → {edit.after}</>}</span>
          </label>}
        <small>{result.proposals[i].reason}</small>
      </div>)}
      <p>采纳后只修改编辑器，仍需手动保存和确认。</p>
      <button className="wx-primary" disabled={!checked.length||staleResult} onClick={accept}>采纳所选到草稿</button>
    </>}
  </>;
}
