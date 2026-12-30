import { memo, useEffect, useLayoutEffect, useRef, useState } from "react";
import { type Place, type Point, type Route, type sample } from "./Route";

type Camera = Point & { scale: number };
type Frame = ReturnType<typeof sample>;
type MapProps = {
  places: Place[]; route: Route; frame: Frame; playing: boolean; reduced: boolean;
  focus?: Place; onSelect: (p: Place) => void; locked?: boolean;
};
const bound = (x: number, min: number, max: number) => Math.max(min, Math.min(max, x));
const limit = (v: Camera) => ({
  x: bound(v.x, 0, 1050), y: bound(v.y, 0, 800), scale: bound(v.scale, .45, 6),
});
const at = (p: Point, c: Camera, w: number, h: number) => ({
  x: (p.x - c.x) * c.scale + w / 2, y: (p.y - c.y) * c.scale + h / 2,
});

const Labels = memo(function Labels({ places, route, focus, onSelect, locked, camera, w, h }: Pick<MapProps,
  "places" | "route" | "focus" | "onSelect" | "locked"> & {camera: Camera; w: number; h: number}) {
  const stops = route.stops.map(s => s.place);
  const ordered = [...new Set([...(focus ? [focus] : []), ...stops, ...places])];
  const blocked: Point[] = [];
  const pins = stops.map(p => at(p, camera, w, h));
  return <>{ordered.map(p => {
    const index = stops.indexOf(p);
    const {x,y} = at(p, camera, w, h);
    if (x < 0 || x > w || y < 0 || y > h) return null;
    const dorm = /宿舍楼/.test(p.name);
    const short = dorm && p !== focus;
    if (short && camera.scale < 2.3) return null;
    const dx = p.name === "北门" ? 78 : p.name === "快递站" ? -20 : 0;
    const dy = p.name === "主教学楼" ? (camera.scale < 1.25 ? 42 : 65) : p.name === "快递站" ? -46 : p.name === "北门" ? -8 : 44;
    // Keep labels fully clickable even when the inspector narrows the map.
    const spot = [[dx,dy],[75,0],[-75,0],[0,56],[0,-70],[72,48],[-72,48]]
      .map(([a,b]) => ({x:bound(x+a,55,w-55),y:bound(y+b,25,h-25)}))
      .find(q => !(q.x>w-116 && q.y<260) && !blocked.some(v => Math.abs(v.x-q.x)<108 && Math.abs(v.y-q.y)<46)
        && !pins.some(v => Math.abs(v.x-q.x)<58 && v.y-q.y > -31 && v.y-q.y < 60));
    if (!spot) return null;
    blocked.push(spot);
    return <button key={p.place_id} className="wx-poi" aria-label={"定位" + p.name}
      disabled={locked} aria-disabled={locked || undefined} title={locked ? "普通草稿已锁定校园节点" : undefined}
      style={{left:spot.x,top:spot.y}} onClick={() => onSelect(p)}
      data-route={index >= 0} data-last={index === stops.length-1} aria-pressed={focus === p}>
      <span>{index >= 0 && <b>{index+1}</b>}{short ? p.name.split("号")[0] : p.name}</span>
    </button>;
  })}</>;
});

export default function CampusMap({places, route, frame, focus, playing, reduced, onSelect, locked}: MapProps) {
  const map = useRef<HTMLDivElement>(null);
  const drag = useRef<{id: number; x: number; y: number; camera: Camera} | null>(null);
  const [{w,h}, size] = useState({w: 800, h: 600});
  const [manual, setManual] = useState<Camera>();
  const [view, setView] = useState<"route" | "full" | "focus">("route");
  const camera = manual ?? (view === "full"
    ? {x:535,y:395,scale:Math.min(w/975,(h-78)/800)}
    : focus && view === "focus"
      ? {x:focus.x,y:focus.y,scale:2.5}
      : {x:651,y:198,scale:Math.min((w-48)/510,(h-96)/322)});
  const {scale} = camera;
  const project = (p: Point) => at(p,camera,w,h);
  const fox = project(frame);
  const origin = project({x:-300,y:-300});
  const mode = frame.north ? (playing && !reduced ? "north" : "back") :
    reduced ? "" : playing && frame.scene.leg ? "walk" : "idle";

  useLayoutEffect(() => {
    const observer = new ResizeObserver(([entry]) => size({w: entry.contentRect.width, h: entry.contentRect.height}));
    observer.observe(map.current!);
    return () => observer.disconnect();
  }, []);
  useLayoutEffect(() => { setManual(undefined); setView(focus ? "focus" : "route"); }, [focus,route]);

  useLayoutEffect(() => {
    if (playing) { setView("route"); setManual(undefined); }
  }, [playing]);

  function zoom(factor: number, dx = 0, dy = 0) {
    const next = bound(scale * factor,.45,6);
    const shift = 1 / scale - 1 / next;
    setManual(limit({x:camera.x + dx * shift, y:camera.y + dy * shift, scale:next}));
  }
  useEffect(() => {
    const el = map.current!;
    function wheel(event: WheelEvent) {
      event.preventDefault();
      const rect = el.getBoundingClientRect();
      zoom(event.deltaY < 0 ? 1.18 : 1/1.18,event.clientX-rect.left-w/2,event.clientY-rect.top-h/2);
    }
    el.addEventListener("wheel", wheel, {passive:false});
    return () => el.removeEventListener("wheel",wheel);
  }, [camera.x,camera.y,scale,w,h]);

  const legs = route.scenes.filter(s => s.leg);
  const active = frame.scene.index - Number(!frame.scene.leg);
  const ordered = [...legs.filter(s => s.index !== active), ...legs.filter(s => s.index === active)];
  const fit = (campus: boolean) => {
    setView(campus ? "full" : "route");
    setManual(undefined);
  };
  return <section className="wx-canvas" aria-label="校园地图">
    <div ref={map} className="wx-map" tabIndex={0} aria-label="方向键平移地图，加减键缩放，Home 还原路线"
      onKeyDown={e => {
        if (e.key === "+" || e.key === "=") zoom(1.2);
        else if (e.key === "-") zoom(1/1.2);
        else if (e.key === "Home") fit(false);
        else if (e.key.startsWith("Arrow")) {
          const step = 60/scale;
          setManual(limit({scale, x:camera.x + (e.key==="ArrowRight"?step:e.key==="ArrowLeft"?-step:0),
            y:camera.y + (e.key==="ArrowDown"?step:e.key==="ArrowUp"?-step:0)}));
        } else return;
        e.preventDefault();
      }}
      onPointerDown={e => {
        if ((e.target as Element).closest("button") || e.button !== 0) return;
        drag.current = {id:e.pointerId, x:e.clientX,y:e.clientY,camera};
        e.currentTarget.setPointerCapture(e.pointerId);
      }}
      onLostPointerCapture={() => {drag.current=null;}}
      onPointerMove={e => {
        const d = drag.current;
        if (!d || d.id !== e.pointerId) return;
        setManual(limit({scale, x:d.camera.x+(d.x-e.clientX)/scale, y:d.camera.y+(d.y-e.clientY)/scale}));
      }}>
      <img className="wx-art" alt="脱敏校园手绘地图" draggable={false} src="/campus-map.svg"
        style={{left:origin.x,top:origin.y,width:1700*scale,height:1400*scale}}/>
      <svg className="wx-path" aria-hidden="true" width={w} height={h}>
        {ordered.map(s => {
          const pts = s.leg!.points.map(project);
          const line = pts.map(p => p.x + "," + p.y).join(" ");
          const percent = frame.scene === s ? frame.part : s.end <= frame.scene.start ? 1 : 0;
          return <g key={s.index}>
            <polyline stroke="#153f384d" strokeWidth="13" points={line}/>
            <polyline stroke="#fffaf0" strokeWidth="10" points={line}/>
            <polyline stroke="#287776" strokeWidth="6" points={line}/>
            {percent > 0 && <polyline className="wx-travelled" stroke="#88a89b" strokeWidth="6" points={line}
              pathLength="100" strokeDasharray={percent*100+" 101"}/>}
            {pts.slice(1).map((p,i) => {
              const a=pts[i],dx=p.x-a.x,dy=p.y-a.y;
              const count = Math.floor(Math.hypot(dx,dy)/48);
              return Array.from({length:count},(_,j) => {
                const t = (j+.5)/count;
                return <path key={i+"-"+j} d="M-2 -2L1 0L-2 2" stroke="white" strokeWidth="1.5"
                  transform={"translate("+(a.x+dx*t)+" "+(a.y+dy*t)+") rotate("+Math.atan2(dy,dx)*180/Math.PI+")"}/>;
              });
            })}
          </g>;
        })}
        {places.map(p => {
          const q=project(p), stop=route.stops.some(s=>s.place===p);
          return <circle key={p.place_id} cx={q.x} cy={q.y} r={p===focus?10:stop?8:3}
            fill={p===focus?"#163934":stop?"#c3613d":"#598273"} stroke="#fff9eb" strokeWidth={stop?2.5:1}/>;
        })}
      </svg>
      <Labels {...{places, route, focus, onSelect, locked, camera,w,h}}/>
      <img className="wx-fox" src={"/fox.svg?pose="+mode+"#"+mode} alt="小序" style={{
        left:fox.x,top:fox.y, transform:"translate(-50%,-91%) scaleX("+(frame.west?-1:1)+")",
      }}/>
    </div>
    <div className="wx-controls">
      <b aria-hidden="true">N<svg width="18" height="18" viewBox="0 0 20 20"><path d="M10 0 2 19 10 14" fill="#2d7776"/><path d="M10 0 18 19 10 14" fill="#9cb7ad"/></svg></b>
      <button aria-label="放大地图" onClick={() => zoom(1.25)}>＋</button>
      <button aria-label="缩小地图" onClick={() => zoom(.8)}>−</button>
      <button aria-label="行程全览" title="行程全览" onClick={() => fit(false)}>⌖</button>
      <button aria-label="全校地图" title="全校地图" onClick={() => fit(true)}>全校</button>
    </div>
  </section>;
}
