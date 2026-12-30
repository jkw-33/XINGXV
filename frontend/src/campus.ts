import { api, apiFetch, ApiError } from "./api";
import { clock, type Draft, type Place, type Route, type Point } from "./Route";

type Location = { location_id:string; name:string; aliases:string[]; arrival_node:string };
type Edge = { edge_id:string; geometry:[number,number][] };
type Snapshot = {
  snapshot_id:string; snapshot_version:number; package_sha256:string;
  locations:Location[]; nodes:(Point & {node_id:string})[]; edges:Edge[];
};
type Content = {
  day:string; earliest_start:number; start:string;
  tasks:{task_id:string;location_id:string;duration_seconds:number}[];
};
type Document = {content:Content;title:string|null;memory_impact?:{memory_id:string}[]};
export type Saved = Document & {
  draft_id:string; version:number; input_digest:string; snapshot_id:string; status:string;
};
export type DraftCheck = {kind:"campus-day"|"unsupported";source:string;missing:string[];type:string};
type Index = {
  draft:Saved|null;
  plan:{plan_id:string;items:{version:number}[]}|null;
  feedback:{progress_id:string;current_time:number}|null;
};
type Result = {
  plan_id:string; version:number; snapshot_id:string; draft:Document; status:string;
  configuration:{total_distance_mm:number;total_travel_seconds:number};
  timeline:{step_type:string;task_id:string;to_place:string;start:number;end:number}[];
  route:{edge_ids:string[];distance_mm:number;duration_seconds:number;end:number}[];
};
type Operation = {operation_id:string;status:string;result?:{code?:string;plan_id:string;plan_version:number}};
export type Version = {id:number;draft:Draft;route:Route|null};
export type Campus = {
  account:string; snapshot:Snapshot; places:Place[]; index:Index; versions:Version[];
  model:string; draftCheck?:DraftCheck;
};

function scoped<T>(account:string, path:string) {
  return apiFetch<T>(path, {headers:{"X-XINGXV-Account":account}});
}

// A dropped response can follow a committed transaction. Keep the ID for an
// identical retry within this workspace, never persist draft data in storage.
const retries = new WeakMap<Campus | Saved, Map<string,string>>();
async function write<T>(owner:Campus | Saved, account:string, path:string, body:object, method="POST") {
  const keys = retries.get(owner) ?? new Map<string,string>();
  retries.set(owner,keys);
  const key = JSON.stringify([account,path,method,body]);
  const operation_id = keys.get(key) ?? crypto.randomUUID();
  keys.set(key,operation_id);
  try {
    const result = await apiFetch<T>(path, {
      headers:{"X-XINGXV-Account":account}, method, body:JSON.stringify({operation_id,...body}),
    });
    keys.delete(key);
    return result;
  } catch (e) {
    if (e instanceof ApiError && e.status>=400 && e.status<500 && e.status!==408) keys.delete(key);
    throw e;
  }
}

export function fields(source:Document, places:Place[]): Draft {
  const {content:c} = source;
  const lunch = c.tasks.find(t=>t.task_id==="lunch");
  const meal = places.find(p=>p.place_id===lunch?.location_id);
  if (!lunch || !meal || !c.day || c.earliest_start==null || !lunch.duration_seconds ||
      c.tasks.some(t=>!["class","lunch","parcel"].includes(t.task_id))) {
    throw new Error("此草稿超出校园午餐模板范围，请通过草稿 API 查看或修改。");
  }
  return {memoryId:source.memory_impact?.[0]?.memory_id,day:c.day, start:clock(c.earliest_start), midway:c.start==="main-teaching-building",
    lunch:meal.name, minutes:lunch.duration_seconds/60,
    parcel:c.tasks.some(t=>t.task_id==="parcel"), note:source.title ?? ""};
}

// The server chooses the path, order and time. Only playback duration is compressed.
function present(source:Result, places:Place[], snapshot:Snapshot): Version {
  const draft = fields(source.draft, places);
  const id = source.version;
  if (source.snapshot_id!==snapshot.snapshot_id) throw new Error("历史快照不匹配");
  if (source.status!=="feasible") return {id,draft,route:null};
  const location = (key:string) => {
    const p = places.find(v=>v.place_id===key);
    if (!p) throw new Error("路线地点缺失");
    return p;
  };
  const c = source.draft.content;
  const start = c.earliest_start;
  const route:Route = {
    mm:source.configuration.total_distance_mm, seconds:source.configuration.total_travel_seconds,
    total:0, scenes:[], stops:[{place:location(c.start), arrive:start,begin:start,leave:start,
      task:draft.midway?"从主教学楼继续":"出发",kind:"起点",cue:0}],
  };
  const edges = new Map(snapshot.edges.map(e=>[e.edge_id,e.geometry]));
  const names:Record<string,[string,string]> = {
    class:["上课","固定"], lunch:["午饭","必做"], parcel:["取件","可选"],
  };
  const tasks = source.timeline.filter(t=>t.step_type==="task");
  if (!tasks.length || tasks.length!==source.route.length) throw new Error("行程分段不完整");
  tasks.forEach((task,i)=>{
    const travel = source.route[i];
    const place = location(task.to_place);
    const points = travel.edge_ids.flatMap((key,k)=>{
      const geometry = edges.get(key);
      if (!geometry) throw new Error("路线缺少道路几何");
      return geometry.slice(k?1:0).map(([x,y])=>({x,y}));
    });
    const lengths = points.slice(1).map((p,k)=>Math.hypot(p.x-points[k].x,p.y-points[k].y));
    const leg = {mm:travel.distance_mm, seconds:travel.duration_seconds,points,lengths,
      length:lengths.reduce((sum,n)=>sum+n,0)};
    const prev = route.stops[i];
    const cue = route.total + 5 + Math.min(8,leg.seconds/170);
    route.scenes.push({start:route.total,end:cue,index:i,title:prev.place.name+" → "+place.name,
      from:prev.leave,to:travel.end,leg});
    route.total = cue;
    const [label,kind] = names[task.task_id];
    route.stops.push({place,arrive:travel.end,begin:task.start,leave:task.end,task:label,kind,leg,cue});
    if (task.start>travel.end) {
      route.scenes.push({start:cue,end:cue+1.5,index:i+1,title:"等候 · "+place.name,from:travel.end,to:task.start});
      route.total += 1.5;
    }
    route.scenes.push({start:route.total,end:route.total+3.5,index:i+1,title:label+" · "+place.name,
      from:task.start,to:task.end});
    route.total += 3.5;
  });
  return {id,draft,route};
}

export async function loadCampus(account:string):Promise<Campus> {
  const index = await scoped<Index>(account,"/workspace");
  const snapshotId = index.draft?.snapshot_id ?? (await api.campus()).snapshot_id;
  const snapshot = await scoped<Snapshot>(account,"/spaces/campus/snapshots/"+snapshotId);
  if (snapshot.snapshot_id!==snapshotId) throw new Error("校园快照已变化，请重新连接");
  const nodes = new Map(snapshot.nodes.map(n=>[n.node_id,n]));
  const places = snapshot.locations.map(p=>{
    const node=nodes.get(p.arrival_node);
    if (!node) throw new Error("缺少到达点 · "+p.name);
    return {place_id:p.location_id,name:p.name,aliases:p.aliases,x:node.x,y:node.y};
  });
  const config = await api.modelConfig().catch(()=>null);
  const model = config?.configured ? config.chat_model : config ? "未配置" : "暂不可用";
  // Keep unsupported drafts visible to the checker. The route workspace stays
  // locked until the user explicitly maps and confirms a campus-day draft.
  let draftCheck: DraftCheck | undefined;
  if (index.draft) {
    const template = (index.draft.content as Content & {template?:string}).template;
    if (template !== "campus-day") {
      const content = index.draft.content as unknown as Record<string, unknown>;
      const missing = ["space_type", "place_id", "route"].filter(key => !(key in content));
      draftCheck = {kind:"unsupported",type:template || "普通草稿",source:"接口草稿",missing};
    } else fields(index.draft,places);
  }
  const binding = index.draft?.memory_impact?.[0];
  if (index.draft && binding) {
    // A deleted/disabled preference stays in the frozen plan, but must not
    // be resubmitted as an active binding when editing after a reload.
    const active = await scoped<{items:{memory_id:string}[]}>(account,"/memories");
    if (!active.items.some(m=>m.memory_id===binding.memory_id)) {
      index.draft = {...index.draft,memory_impact:[]};
    }
  }
  const versions:Version[]=[];
  if (index.plan) {
    const base = "/plans/"+index.plan.plan_id+"/versions/";
    for (const item of index.plan.items.slice(-20)) {
      const result = await scoped<Result>(account,base+item.version);
      versions.push(present(result,places,snapshot));
    }
  }
  return {account,snapshot,places,index,versions,model,draftCheck};
}

export async function save(campus:Campus, draft:Draft, base:Saved|null) {
  const [hour,minute] = draft.start.split(":").map(Number);
  const lunch = campus.places.find(p=>p.name===draft.lunch);
  if (!lunch) throw new Error("请选择午饭地点");
  const content = {
    template:"campus-day",day:draft.day,start:draft.midway?"main-teaching-building":"north-gate",
    earliest_start:hour*3600+minute*60,latest_end:46800,
    tasks:[
      ...(!draft.midway?[{task_id:"class",title:"上课",kind:"fixed",location_id:"main-teaching-building",
        fixed_start:36000,fixed_end:41400}]:[]),
      {task_id:"lunch",title:"午饭",kind:"required",location_id:lunch.place_id,
        duration_seconds:draft.minutes*60,window_start:41400},
      ...(draft.parcel?[{task_id:"parcel",title:"取件",kind:"optional",location_id:"parcel-station",
        duration_seconds:600,window_start:41400,priority:1}]:[]),
    ],
  };
  const body = {title:draft.note, content, memory_id:draft.memoryId ?? null};
  const result = base
    ? await write<{draft:Saved}>(campus,campus.account,"/drafts/"+base.draft_id,
      {...body,expected_version:base.version},"PATCH")
    : await write<{draft:Saved}>(campus,campus.account,"/drafts",{...body,snapshot_id:campus.snapshot.snapshot_id});
  return result.draft;
}

export async function archiveDraft(account:string, draftId:string, operationId:string) {
  return apiFetch<{draft_id:string;status:string;previous_status:string}>("/drafts/"+encodeURIComponent(draftId), {
    method:"DELETE", headers:{"X-XINGXV-Account":account}, body:JSON.stringify({operation_id:operationId}),
  });
}

export async function restoreDraft(account:string, draftId:string, operationId:string, archiveOperationId:string) {
  return apiFetch<{draft_id:string;status:string;restored:boolean}>("/drafts/"+encodeURIComponent(draftId)+"/restore", {
    method:"POST", headers:{"X-XINGXV-Account":account}, body:JSON.stringify({operation_id:operationId,archive_operation_id:archiveOperationId}),
  });
}

const recorded = new WeakMap<Campus,{progress_id:string;current_time:number}>();
export async function replan(campus:Campus, time:string) {
  const [h,m] = time.split(":").map(Number);
  const base="/plans/"+campus.index.plan!.plan_id;
  const expected_version=campus.versions.at(-1)!.id;
  const current_time=h*3600+m*60;
  const prior=campus.index.feedback ?? recorded.get(campus);
  if (prior && prior.current_time!==current_time) throw new Error("已记录下课时间，请刷新后继续重排");
  const {progress_id}=prior ?? await write<{progress_id:string}>(campus,campus.account,base+"/progress",
    {expected_version,location_id:"main-teaching-building",current_time,completed:["class"]});
  recorded.set(campus,{progress_id,current_time});
  const response=await write<{draft:Saved}>(campus,campus.account,base+"/replan",{expected_version,progress_id});
  return response.draft;
}

export async function confirmSaved(account:string, saved:Saved) {
  let op = await write<Operation>(saved,account,"/drafts/"+saved.draft_id+"/confirm-and-plan",{
    expected_version:saved.version,snapshot_id:saved.snapshot_id,input_digest:saved.input_digest,confirmed:true,
  });
  for (let i=0;op.status==="running" && i<24;i++) {
    await new Promise(resolve=>setTimeout(resolve,300));
    op=await scoped<Operation>(account,"/operations/"+op.operation_id);
  }
  if (op.status!=="completed") throw new Error("规划未完成，请重试 · "+(op.result?.code??op.status));
}
