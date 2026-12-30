// Run against an isolated no-key deployment with Playwright and Chrome.
const { chromium } = require("playwright");
const { randomUUID } = require("node:crypto");
const assert = require("node:assert/strict");
const path = require("node:path");

const origin = "http://127.0.0.1:" + Number(process.argv[2] || 18084);
const dir = process.env.XINGXV_DEMO_DIR;
const viewport = {width:1440,height:900};

async function run(browser) {
  const context = await browser.newContext({
    viewport, baseURL:origin, reducedMotion:"no-preference",
    ...(dir ? {recordVideo:{dir,size:viewport}} : {}),
  });
  const api = context.request;
  const registered = await api.post("/api/v1/auth/register", {
    headers:{Origin:origin,"X-XINGXV-Request":"1"},
    data:{login_name:"campus-"+randomUUID().slice(0,6),password:randomUUID()},
  });
  assert.equal(registered.status(),201);
  const get = async resource => {
    const response = await api.get("/api/v1/"+resource);
    assert.equal(response.status(),200);
    return response.json();
  };
  assert.equal((await get("model/config")).configured,false);
  const page = await context.newPage();
  page.setDefaultTimeout(9000);
  const errors = [];
  page.on("pageerror",e=>errors.push(e.message));
  const button = name=>page.getByRole("button",{name,exact:true});
  const text = name=>page.getByText(name,{exact:true});
  const hold = async ms=>{if(dir) await page.waitForTimeout(ms)};
  const click = async name=>{await button(name).click();await hold(650)};
  const workspace = page.getByRole("region",{name:"校园路线工作区"});
  const panel = page.locator(".wx-inspector");
  const title = page.locator(".wx-example");
  const saved = button("确认并规划");
  const confirm = async version=>{
    await click("确认并规划");
    await panel.waitFor({state:"hidden"});
    await title.filter({hasText:"V"+version}).waitFor();
    const state = await get("workspace");
    assert.equal(state.plan.items.at(-1).version,version);
    return state.plan.plan_id;
  };
  const assertLayout = async () => {
    const ok = await page.evaluate(()=>{
      const rect = s=>document.querySelector(s).getBoundingClientRect();
      const top=rect(".wx-toolbar"), map=rect(".wx-canvas"), bar=rect(".wx-bottom"),
        side=rect(".wx-inspector"), track=rect(".wx-track input");
      return document.documentElement.scrollWidth<=innerWidth && document.documentElement.scrollHeight<=innerHeight
        && map.width>200 && map.right<=side.left+1 && top.bottom<=side.top+1 && side.bottom<=bar.top+1
        && track.bottom<=innerHeight && track.width>150;
    });
    assert.ok(ok,"Map, controls and inspector must remain accessible");
  };
  try {
    await page.goto("/");
    await workspace.waitFor();
    await hold(1200);
    await click("查找地点");
    await page.getByLabel("搜索地点或别名").fill("食堂");
    await text("3 个地点").waitFor();
    await hold(900);
    await click("关闭检查器");
    await click("对话");
    await page.getByLabel("想怎样调整行程？").fill("09:59 出发，午饭去一食堂，不取件");
    await click("本地解析");
    await text("逐项复核").waitFor();
    const checks = page.locator(".wx-review input:enabled");
    assert.equal(await checks.count(),3);
    for(const check of await checks.all()) {await check.check();await hold(300)}
    await click("采纳所选到草稿");
    assert.equal(await page.getByLabel("出发时间").inputValue(),"09:59");
    assert.equal(await page.getByLabel("午饭地点").inputValue(),"一食堂");
    assert.equal((await get("workspace")).draft,null);
    // Lose a successful response. An identical retry must replay the same write.
    const ids=[];
    if(!dir) await page.route("**/api/v1/drafts", async route=>{
      ids.push(route.request().postDataJSON().operation_id);
      if(ids.length===1) {
        const response = await route.fetch();
        assert.equal(response.status(),201);
        await route.abort();
      } else await route.continue();
    });
    await click("保存草稿");
    if(!dir) {
      await panel.getByRole("alert").waitFor();
      await click("保存草稿");
      await saved.waitFor();
      assert.equal(ids.length,2);
      assert.equal(ids[0],ids[1]);
    }
    await saved.waitFor();
    assert.equal((await get("workspace")).plan,null);
    const planId = await confirm(1);
    assert.ok(await button("角色分镜").isDisabled());
    assert.ok(await button("播放预演").isHidden());
    await hold(1100);
    await click("编辑草稿");
    await page.getByLabel("出发时间").fill("09:58");
    await click("保存草稿");
    assert.equal(await confirm(2),planId);
    const second = await get("plans/"+planId+"/versions/2");
    assert.equal(second.route[0].distance_mm,200000);
    assert.equal(second.route[0].duration_seconds,120);
    await page.getByLabel("预演倍速").selectOption("2");
    await click("播放预演");
    const fox = page.locator(".wx-fox");
    const before = await fox.boundingBox();
    await page.waitForTimeout(dir?3700:650);
    assert.notDeepEqual(await fox.boundingBox(),before);
    await click("暂停预演");
    await click("个人记忆");
    for (const [width,height] of (dir?[[1440,900]]:[[1024,700],[1280,800],[1440,900]])) {
      await page.setViewportSize({width,height});
      await assertLayout();
    }
    await text("＋ 新建候选").click();
    await page.getByLabel("偏好类型").selectOption("canteen-2");
    await hold(700);
    await click("提交候选");
    await button("确认候选").waitFor();
    assert.equal((await get("memories")).items.length,0);
    await click("确认候选");
    await click("采纳到草稿");
    assert.equal(await page.getByLabel("午饭地点").inputValue(),"二食堂");
    await click("保存草稿");
    await saved.waitFor();
    assert.ok((await get("workspace")).draft.memory_impact.length);
    assert.equal(await confirm(3),planId);
    await click("中途重排");
    await page.getByLabel(/确认已完成上课/).check();
    await click("记录并重排");
    assert.equal(await confirm(4),planId);
    await page.reload();
    await workspace.waitFor();
    await title.filter({hasText:"V4"}).waitFor();
    await click("个人记忆");
    await click("删除");
    await click("确认删除");
    await text("记忆已删除").waitFor();
    assert.equal((await get("memories")).items.length,0);
    await click("历史版本");
    await click("回看 V3");
    await title.filter({hasText:"历史"}).waitFor();
    for (const name of ["中途重排","编辑草稿","对话","个人记忆"]) {
      assert.ok(await button(name).isHidden() || await button(name).isDisabled(),name);
    }
    assert.deepEqual((await get("plans/"+planId+"/versions/2")).route,second.route);
    await hold(1100);
    await click("回到当前版本");
    await title.filter({hasText:"V4"}).waitFor();
    await click("播放预演");
    await hold(3400);
    await click("暂停预演");
    if(!dir) {
      await click("新建行程");
      assert.ok(await page.getByLabel("出发时间").isEnabled());
      await click("保存草稿");
      await saved.waitFor();
      const fresh = await get("workspace");
      assert.equal(fresh.plan,null);
      assert.equal(fresh.draft.content.start,"north-gate");
      await page.getByLabel("出发时间").fill("09:53");
      await click("保存草稿");
      await saved.waitFor();
      const changed = await get("workspace");
      assert.equal(changed.draft.draft_id,fresh.draft.draft_id);
      assert.equal(changed.draft.version,2);
      await page.keyboard.press("Escape");
      await page.reload();
      await workspace.waitFor();
      await click("编辑草稿");
      assert.equal(await page.getByLabel("出发时间").inputValue(),"09:53");
      assert.equal((await get("plans/"+planId+"/versions")).items.length,4);
    }
    assert.deepEqual(errors,[]);
    console.log("PASS: review, conflict, correction, playback, layout, preference, replan, erasure and history");
  } catch(error) {
    console.error("Browser errors",errors,"Alerts",await page.getByRole("alert").allTextContents());
    throw error;
  } finally {
    await context.close();
  }
  if(dir) {
    await page.video().saveAs(path.join(dir,"XINGXV.webm"));
    await page.video().delete();
  }
}

(async()=>{
  const browser = await chromium.launch({channel:"chrome",headless:true});
  try {await run(browser)} finally {await browser.close()}
})().catch(error=>{console.error(error);process.exitCode=1});
