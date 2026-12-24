import assert from "node:assert/strict";
import test from "node:test";
import {mkdtemp,cp,readFile,writeFile,rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {createServer} from "node:http";
import {chromium} from "playwright";
import {selection,profileHTML,me} from "./fixtures.mjs";

test("an open Tin tab connects in real Chrome without a refresh or a LinkedIn tab opened by hand", {timeout:60000}, async t=>{
  const dir=await mkdtemp(join(tmpdir(),"tin-connect-mv3-"));t.after(()=>rm(dir,{recursive:true,force:true}));
  const project="00000000-0000-4000-8000-000000000002";
  const server=createServer((req,res)=>{
    req.resume();
    if(req.url==="/"){res.setHeader("Content-Type","text/html");res.end("<!doctype html><title>Tin fixture</title>");return;}
    res.setHeader("Content-Type","application/json");
    if(req.url.endsWith("/pair")){res.end(JSON.stringify({project_id:project}));return;}
    if(req.url.endsWith("/status")){res.end(JSON.stringify({permission:{version:1,mode:"local_only"},cloud_available:true,session_available:false}));return;}
    res.end("null");
  });
  await new Promise(resolve=>server.listen(0,"127.0.0.1",resolve));t.after(()=>new Promise(resolve=>{server.closeAllConnections();server.close(resolve);}));
  const base=`http://127.0.0.1:${server.address().port}`;
  const extension=join(dir,"extension");await cp(new URL("../..",import.meta.url).pathname,extension,{recursive:true});
  const workerFile=join(extension,"src/collection/worker.js");
  await writeFile(workerFile,(await readFile(workerFile,"utf8")).replace("const origins = new Set([",`const origins = new Set([${JSON.stringify(base)},`));
  const context=await chromium.launchPersistentContext(join(dir,"profile"),{channel:"chromium",headless:true,ignoreDefaultArgs:["--disable-extensions"],args:["--enable-unsafe-extension-debugging","--host-resolver-rules=MAP *.linkedin.com ~NOTFOUND"]});t.after(()=>context.close());
  await context.route("https://www.linkedin.com/**",route=>new URL(route.request().url()).pathname==="/voyager/api/me"
    ? route.fulfill({contentType:"application/json",body:JSON.stringify(me)}) : route.fulfill({contentType:"text/html; charset=utf-8",body:profileHTML()}));
  const tin=await context.newPage();await tin.goto(base);
  // Replies are counted, so a request two bridges answer would show.
  await tin.evaluate(()=>{window.replies=[];window.addEventListener("message",event=>{if(event.data?.source==="tin.linkedin.collection.v3")window.replies.push(event.data);});});
  const send=(type,id,payload={})=>tin.evaluate(({type,id,payload})=>window.postMessage({source:"tin.dashboard.collection.v3",type,id,...payload},location.origin),{type,id,payload});
  const ask=async(type,id,payload)=>{
    await send(type,id,payload);
    await tin.waitForFunction(id=>window.replies.some(reply=>reply.id===id),id,{timeout:20000});
    return tin.evaluate(id=>window.replies.filter(reply=>reply.id===id),id);
  };
  // Chrome starts without the extension and installs it while Tin is open, then loads it again,
  // as an update does. The tab is never refreshed.
  const cdp=await context.browser().newBrowserCDPSession();
  const connected=async label=>{
    for(let poll=0;poll<30;poll++) {
      await send("DISCOVER",`${label}-${poll}`);
      await new Promise(resolve=>setTimeout(resolve,400));
      const answer=await tin.evaluate(label=>window.replies.find(reply=>reply.id.startsWith(label)&&reply.ok),label);
      if(answer)return answer;
    }
    return null;
  };
  await cdp.send("Extensions.loadUnpacked",{path:extension});
  assert.equal((await connected("install"))?.payload.reason,"open_linkedin_tab","the open tab is connected and signed out");
  await cdp.send("Extensions.loadUnpacked",{path:extension});
  assert.ok(await connected("update"),"the open tab is connected again after an update");
  const worker=context.serviceWorkers().at(-1);
  const linkedin=()=>context.pages().filter(page=>page.url().startsWith("https://www.linkedin.com/"));
  assert.equal((await ask("DISCOVER","signed-out",{open:true}))[0].payload.reason,"open_linkedin_tab");
  assert.equal(linkedin().length,0);

  await context.addCookies(["li_at","JSESSIONID"].map(name=>({name,value:`fixture-${name}`,domain:".linkedin.com",path:"/",secure:true,httpOnly:name==="li_at",expires:Date.now()/1000+86400})));
  const [one,two]=await Promise.all([ask("DISCOVER","open-one",{open:true}),ask("DISCOVER","open-two",{open:true})]);
  assert.deepEqual([one.length,two.length],[1,1],"each request has one answer");
  assert.equal(one[0].payload.account?.key,selection.actor.key,JSON.stringify(one[0]));
  assert.equal(two[0].payload.account?.key,selection.actor.key);
  assert.equal(linkedin().length,1);
  assert.equal((await worker.evaluate(()=>chrome.tabs.query({url:"https://www.linkedin.com/*"})))[0].active,false);

  // The person is on another tab when Tin asks to come forward.
  await worker.evaluate(()=>chrome.tabs.create({url:"about:blank",active:true}));
  const tinActive=()=>worker.evaluate(async base=>(await chrome.tabs.query({url:"http://127.0.0.1/*"})).find(tab=>tab.url.startsWith(base)).active,base);
  assert.equal(await tinActive(),false);
  assert.equal((await ask("FOCUS","focus"))[0].ok,true);
  assert.equal(await tinActive(),true);

  assert.equal((await ask("PAIR","pair",{grant:"synthetic-grant"}))[0].payload.project_id,project);
  assert.equal((await ask("WAKE","wake"))[0].ok,true);
  const deadline=Date.now()+25000;
  while(Date.now()<deadline&&linkedin().length)await new Promise(resolve=>setTimeout(resolve,200));
  assert.equal(linkedin().length,0,"setup closes the tab it opened");
  const kept=await worker.evaluate(async()=>[await chrome.storage.local.get(null),await chrome.storage.session.get(null)]);
  assert.equal(JSON.stringify([kept,await tin.evaluate(()=>window.replies)]).includes("fixture-li_at"),false,"the sign-in value never leaves Chrome's cookie store");
});
