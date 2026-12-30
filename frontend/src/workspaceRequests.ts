import { apiFetch, ApiError } from "./api";
import type { Saved } from "./campus";

export type Proposal = { action:string; path:string; value:unknown; reason:string };
export type Intent = {
  proposals:Proposal[]; missing_fields:string[];
  entities:{candidates:{location_id:string}[]}[];
  snapshot_id:string; draft:{draft_id:string;version:number}|null;
};
type Item = {
  entity_key:string; memory_type:string; value:Record<string,unknown>;
  space_id:string|null; scope:Record<string,unknown>; status:string;
};
export type Candidate = Item & {candidate_id:string; content_sha256:string};
export type Memory = Item & {memory_id:string; content_version:number; similarity?:number|null};
export type Matches = {items:Memory[]; vector_search:string};
export type Action = "confirm"|"reject"|"disable"|"delete"|"embed";

export function workspaceRequests(account:string) {
  function request<T>(path:string, body?:object, method="POST", signal?:AbortSignal) {
    return apiFetch<T>(path,{
      headers:{"X-XINGXV-Account":account},
      ...(body ? {method,body:JSON.stringify(body)} : {}),
      // Let apiFetch choose the endpoint timeout. Model-backed intent and
      // semantic-search calls need its longer model timeout.
      ...(signal ? {signal} : {}),
    });
  }
  // Retain a write's id after uncertain delivery. Never reuse it for a different account or payload.
  const retries = new Map<string,string>();
  async function write(path:string, data:object, method="POST") {
    const key=JSON.stringify([path,method,data]);
    const operation_id=retries.get(key) ?? crypto.randomUUID();
    retries.set(key,operation_id);
    try {
      // Derive the unique note key from its operation, including on replay.
      const payload = "memory_type" in data && data.memory_type==="note"
        ? {...data,entity_key:"note-"+operation_id} : data;
      await request(path,{operation_id,...payload},method);
      retries.delete(key);
    } catch (e) {
      if (e instanceof ApiError && e.status>=400 && e.status<500 && e.status!==408 &&
          e.code!=="operation_in_progress") retries.delete(key);
      throw e;
    }
  }
  return {
    intent(message:string, draft:Saved|null, use_model:boolean, signal:AbortSignal) {
      return request<Intent>("/intent",{message,use_model,
        ...(draft && {draft_id:draft.draft_id,draft_version:draft.version})},"POST",signal);
    },
    async list(signal:AbortSignal) {
      const [pending,records]=await Promise.all([
        request<{items:Candidate[]}>("/memory-candidates",undefined,"GET",signal),
        request<{items:Memory[]}>("/memories?status=all",undefined,"GET",signal),
      ]);
      return {pending:pending.items,records:records.items.filter(m=>m.status!=="deleted")};
    },
    search(query:string,semantic:boolean,signal:AbortSignal) {
      return request<Matches>("/memories/search",{query,semantic},"POST",signal);
    },
    create(place_id:string,text:string) {
      return write("/memory-candidates",place_id
        ? {entity_key:"lunch",memory_type:"place_preference",value:{place_id}}
        : {memory_type:"note",value:{text}});
    },
    decide(item:Memory|Candidate,action:Action) {
      if ("candidate_id" in item) return write("/memory-candidates/"+encodeURIComponent(item.candidate_id)+"/"+action,
        {content_sha256:item.content_sha256});
      const base="/memories/"+encodeURIComponent(item.memory_id);
      return write(action==="delete"?base:base+"/"+action,
        action==="embed"?{}:{expected_version:item.content_version},action==="delete"?"DELETE":"POST");
    },
  };
}
export type Requests = ReturnType<typeof workspaceRequests>;

export function failure(e:unknown) {
  if (e instanceof ApiError && e.code==="memory_conflict") return "同一范围已有偏好，请先在有效记忆中停用冲突偏好，再确认候选。";
  if (e instanceof ApiError && [404,405,501].includes(e.status)) return "接口暂未就绪，请稍后重试。";
  return e instanceof ApiError ? e.message : "未收到有效响应，请重试。";
}
