export type Point = { x: number; y: number };
export type Place = Point & { place_id: string; name: string; aliases: string[] };
export type Draft = {
  day:string;
  midway: boolean;
  start: string;
  lunch: string;
  minutes: number;
  parcel: boolean;
  note: string;
  memoryId?: string;
};

export const initial: Draft = {
  day: new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date()),
  midway: false, start: "09:55", lunch: "二食堂", minutes: 30, parcel: true, note: "",
};
export const meals = ["一食堂", "二食堂", "三食堂"];
export const clock = (seconds: number, precise = false) =>
  [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, Math.floor(seconds) % 60]
    .slice(0, precise ? 3 : 2).map(n => String(n).padStart(2, "0")).join(":");
export const duration = (s: number) => Math.floor(s / 60) + " 分" + (s % 60 ? " " + s % 60 + " 秒" : "");
export const meters = (mm: number) => Math.round(mm / 1000).toLocaleString("zh-CN") + " 米";

// M2-002 example directed paths. Only the intermediate vertices are fixed.
// Endpoints and every interactive place come from the caller's campus.
type Link = [number, number, [number, number][]];
const fromSchool: Record<string, Link> = {
  一食堂: [2103705, 1263, [[516,63],[424,63],[424,180],[608,180],[608,268],[640,268]]],
  二食堂: [2340742, 1405, [[516,63],[424,63],[424,180],[608,180],[674,180],[674,190],[674,210],[674,220],[674,230],[674,250],[674,268],[706,268]]],
  三食堂: [2552073, 1532, [[516,63],[795,63],[805,180],[812,268],[820,358],[773,358]]],
};
const toParcel: Record<string, Link> = {
  一食堂: [1345760, 808, [[640,268],[674,268],[706,268],[738,268],[812,268],[820,358],[883,358]]],
  二食堂: [1093908, 657, [[706,268],[738,268],[812,268],[820,358],[883,358]]],
  三食堂: [592593, 356, [[773,358],[820,358],[883,358]]],
};

type Leg = { mm: number; seconds: number; points: Point[]; lengths: number[]; length: number };
type Stop = {
  place: Place; arrive: number; begin: number; leave: number;
  task: string; kind: string; leg?: Leg; cue: number;
};
export type Scene = {
  start: number; end: number; index: number; title: string;
  from: number; to: number; leg?: Leg;
};
export type Route = {
  stops: Stop[]; scenes: Scene[]; total: number; mm: number; seconds: number;
};

export function buildRoute(places: Place[], draft: Draft): Route | string {
  const gate = places.find(p => p.name === "北门");
  const school = places.find(p => p.name === "主教学楼");
  const meal = places.find(p => p.name === draft.lunch);
  const parcel = places.find(p => p.name === "快递站");
  if (!gate || !school || !meal || (draft.parcel && !parcel)) return "校园地点不全，暂时无法预演这条示例路线。";
  if (!draft.start) return "请填写时间。";
  const [h, m] = draft.start.split(":").map(Number);
  const time = 3600 * h + 60 * m;
  if (draft.midway && time < 41400) return "课程在 11:30 结束，请核对当前时间。";
  if (!draft.midway && time > 35880) return "步行需要 120 秒，请在 09:58 或之前出发。";
  const stops: Stop[] = [{
    place: draft.midway ? school : gate, arrive: time, begin: time, leave: time,
    task: draft.midway ? "从主教学楼继续" : "出发", kind: "起点", cue: 0,
  }];
  const scenes: Scene[] = [];
  let total = 0, mm = 0, seconds = 0;
  function add(place: Place, [distance, travel, via]: Link, task: string, kind: string, stay: number) {
    const prev = stops[stops.length - 1];
    const points = [prev.place, ...via.map(([x, y]) => ({ x, y })), place];
    const lengths = points.slice(1).map((p, i) => Math.hypot(p.x - points[i].x, p.y - points[i].y));
    const leg = { mm: distance, seconds: travel, points, lengths, length: lengths.reduce((a,b) => a+b, 0) };
    mm += distance;
    seconds += travel;
    const arrive = prev.leave + travel;
    const begin = kind === "固定" ? 36000 : arrive;
    const leave = begin + stay;
    const index = stops.length;
    // Presentation time is compressed independently of the simulated clock.
    const cue = total + 5 + Math.min(8, travel / 170);
    scenes.push({ start: total, end: cue, from: prev.leave, to: arrive, index: index - 1,
      title: prev.place.name + " → " + place.name, leg });
    stops.push({ place, arrive, begin, leave, task, kind, leg, cue });
    if (begin > arrive) scenes.push({ start: cue, end: cue + 1.5, index, title: "等候 · " + place.name, from: arrive, to: begin });
    total = scenes.at(-1)!.end;
    scenes.push({ start: total, end: total + 3.5, index, title: task + " · " + place.name, from: begin, to: leave });
    total += 3.5;
  }
  if (!draft.midway) add(school, [200000, 120, [[516,63]]], "上课", "固定", 5400);
  add(meal, fromSchool[draft.lunch], "午饭", "必做", draft.minutes * 60);
  if (draft.parcel && parcel) add(parcel, toParcel[draft.lunch], "取件", "可选", 600);
  if (stops.at(-1)!.leave > 46800) return "超过 13:00，请缩短午饭时间、提前出发或取消取件。";
  return { stops, scenes, mm, seconds, total };
}

export function sample(route: Route, time: number) {
  const scene = route.scenes.find(s => time < s.end) ?? route.scenes.at(-1)!;
  const part = Math.max(0, Math.min(1, (time - scene.start) / (scene.end - scene.start)));
  const now = Math.floor(scene.from + (scene.to - scene.from) * part);
  let { x, y } = route.stops[scene.index].place;
  let west = false, north = false;
  if (scene.leg) {
    const { length, lengths, points } = scene.leg;
    let left = part * length;
    for (const [i, size] of lengths.entries()) {
      if (left > size) { left -= size; continue; }
      const dx = points[i + 1].x - points[i].x, dy = points[i + 1].y - points[i].y;
      x = points[i].x + dx * left / (size || 1);
      y = points[i].y + dy * left / (size || 1);
      north = -dy > Math.abs(dx);
      west = -dx > Math.abs(dy);
      break;
    }
  }
  return { x, y, west, north, scene, now, part, ended: time >= route.total };
}

export function Timeline({ route, scene, onStop, locked }: {
  route: Route; scene: Scene; onStop: (index: number, cue: number) => void; locked?: boolean;
}) {
  return <div className="wx-stops">
    {route.stops.map((s, i) => {
      const here = i === scene.index;
      const leg = route.scenes.find(a => a.index === i - 1 && a.leg);
      return <div key={s.place.place_id}>
        {s.leg && leg && <button className="wx-leg" disabled={locked} aria-disabled={locked || undefined} aria-current={scene === leg}
          onClick={() => onStop(i, leg.start)}>
          {meters(s.leg.mm)} · {duration(s.leg.seconds)} <span>›</span>
        </button>}
        <button className="wx-stop" disabled={locked} aria-disabled={locked || undefined} aria-current={here ? "step" : undefined}
          data-past={i < scene.index} onClick={() => onStop(i, s.cue)}>
          <time>{clock(s.arrive)}</time><b>{i+1}</b>
          <span><strong>{s.place.name}</strong>
            {i > 0 && <small>{s.task}　{clock(s.begin)} – {clock(s.leave)}</small>}
          </span><em>{s.kind}</em>
        </button>
        {s.begin > s.arrive && <small className="wx-early">提前 {duration(s.begin - s.arrive)}到达</small>}
      </div>;
    })}
  </div>;
}
