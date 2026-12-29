import assert from "node:assert/strict";
import fs from "node:fs/promises";
import http from "node:http";
import path from "node:path";
import test from "node:test";
import {chromium} from "playwright";

const STORE = /^https:\/\/chromewebstore\.google\.com\/detail\/tin-computer-for-linkedin\//;

// A Tin tab with a synthetic Tin for Chrome behind it, driven through window.extension.
async function setup({named = true, connected = false, session = "available", confirmedAt = new Date().toISOString(), userAgent, extension = {}} = {}, run) {
  const assets=path.resolve("src/tin_lite/static");
  const project={id:"project-one",name:"Example project",workspace_id:"workspace",member_count:1};
  let configuration={};
  const fixture={connected};
  const calls=[], errors=[];
  const account=named ? {key:"https://www.linkedin.com/in/fixture-owner",profile_url:"https://www.linkedin.com/in/fixture-owner",name:"Avery Example"} : {key:"avatar:/dms/image/v2/FIXTURE",profile_url:null,name:""};
  const later=()=>new Date(Date.now()+86400000).toISOString();
  if(connected)configuration={actor:account,collection_permission:{version:1,mode:"cloud_preferred",confirmed_at:confirmedAt},session_state:session,session_expires_at:later()};
  const integration=()=>({key:"network.linkedin",name:"LinkedIn",badge:"in",description:"Collect visible connections.",unlocks:["Collect connections"],configured:true,connection_id:fixture.connected?"connection-one":null,status:fixture.connected?"connected":"available",configuration,external_account_label:fixture.connected?"":null});
  const server=http.createServer(async(req,res)=>{
    const url=new URL(req.url,"http://localhost");
    const send=value=>{res.setHeader("Content-Type","application/json");res.end(JSON.stringify(value));};
    if(url.pathname==="/integrations"){res.setHeader("Content-Type","text/html");return res.end((await fs.readFile(path.join(assets,"index.html"),"utf8")).replaceAll("{{ASSET_VERSION}}","test").replaceAll("{{CLERK_PUBLISHABLE_KEY}}","").replaceAll("{{BILLING_ENABLED}}","false"));}
    if(url.pathname.startsWith("/assets/")){
      try{const file=path.join(assets,url.pathname.slice(8));res.setHeader("Content-Type",file.endsWith(".js")?"text/javascript":file.endsWith(".css")?"text/css":file.endsWith(".svg")?"image/svg+xml":"application/octet-stream");return res.end(await fs.readFile(file));}catch{res.writeHead(404).end();return;}
    }
    if(["POST","PUT"].includes(req.method)){
      let raw="";for await(const c of req)raw+=c;const body=JSON.parse(raw);calls.push({path:url.pathname,body});
      assert.equal(body.consent_version,1);assert.deepEqual(body.actor,account);
      configuration={actor:account,collection_permission:{version:1,mode:body.mode,confirmed_at:new Date().toISOString()},...(body.mode!=="local_only"?{session_state:fixture.session||"available",session_expires_at:later()}: {})};fixture.connected=true;
      return send(url.pathname.endsWith("/pairing")?{grant:"synthetic-one-use-grant",project_id:project.id}:{permission:configuration.collection_permission});
    }
    if(url.pathname==="/api/projects")return send([project]);
    if(url.pathname.endsWith("/integrations"))return send([integration()]);
    if(url.pathname.endsWith("/system"))return send({workflow_count:0,running_count:0,waiting_count:0,runs_this_month:0});
    if(url.pathname.startsWith("/api/"))return send([]);
    res.writeHead(404).end();
  });
  await new Promise(resolve=>server.listen(0,"127.0.0.1",resolve));
  const base=`http://127.0.0.1:${server.address().port}`;
  const browser=await chromium.launch({headless:true});
  try{
    const context=await browser.newContext({viewport:{width:1280,height:1000},...(userAgent?{userAgent}:{})});
    await context.route("**/*",route=>route.request().url().startsWith(base)?route.continue():route.abort());
    await context.addInitScript(({account,extension})=>{
      window.Clerk={load:async()=>{},isSignedIn:true,user:{id:"member"},session:{getToken:async()=>"synthetic"}};
      window.opened=[];window.open=url=>{window.opened.push(url);return null;};
      window.extensionMessages=[];
      // A refresh keeps what the browser has: the extension, its pairing and the LinkedIn sign-in.
      window.extension={installed:false,signedIn:false,project:null,ready:false,protocol:4,reason:"",dead:false,wakes:true,...extension,...JSON.parse(sessionStorage.getItem("fixture-extension")||"{}")};
      window.addEventListener("message",event=>{
        const req=event.data,ext=window.extension;if(req?.source!=="tin.dashboard.collection.v3"||!ext.installed)return;
        window.extensionMessages.push(req.type);
        const reply=value=>window.postMessage({source:"tin.linkedin.collection.v3",id:req.id,...value},location.origin);
        if(ext.dead)return reply({ok:false,error:"extension_unavailable"});
        if(req.type==="DISCOVER")return reply({ok:true,payload:{version:"0.4.5",protocol:ext.protocol,project_id:ext.project,account:ext.signedIn?account:null,reason:ext.reason||(ext.signedIn?"":"open_linkedin_tab"),cloud_available:true,session_available:ext.ready}});
        if(req.type==="PAIR"){ext.project="project-one";return reply({ok:true,payload:{connected:true,project_id:"project-one"}});}
        if(req.type==="WAKE"){if(ext.diesOnWake)ext.dead=true;else if(ext.wakes)setTimeout(()=>{ext.ready=true;},300);return reply({ok:true,payload:{}});}
      });
    },{account,extension});
    const page=await context.newPage();page.on("pageerror",error=>errors.push(error.message));
    await page.goto(`${base}/integrations?project=project-one`);
    const card=page.locator('[data-linkedin-card="network.linkedin"]');
    await card.waitFor();
    await run({page,card,dialog:page.getByRole("dialog"),calls,server:fixture,set:values=>page.evaluate(values=>Object.assign(window.extension,values),values),opened:()=>page.evaluate(()=>window.opened),messages:()=>page.evaluate(()=>window.extensionMessages)});
    assert.deepEqual(errors,[]);
  } finally {await browser.close();await new Promise(resolve=>server.close(resolve));}
}

const shot=(locator,name)=>process.env[name]?locator.screenshot({path:process.env[name]}):null;
const connect=card=>card.getByRole("button",{name:"Connect",exact:true});
const absent=page=>page.waitForTimeout(3300); // the page has asked and nothing answered

test("each missing step shows alone and the setup moves on by itself",{timeout:60000},async()=>{
  await setup({},async({page,card,dialog,calls,set,opened,messages})=>{
    await absent(page);
    await connect(card).click();
    // The click itself opens the store; the dialog waits behind it.
    assert.match((await opened())[0],STORE);
    await dialog.getByRole("heading",{name:"Add Tin for Chrome"}).waitFor();
    await dialog.getByText("Once it's added, refresh this page.").waitFor();
    assert.equal(await dialog.getByRole("button",{name:"Connect",exact:true}).count(),0);
    await shot(dialog,"TIN_LINKEDIN_INSTALL_SCREENSHOT");
    await dialog.getByRole("button",{name:"Open Chrome Web Store"}).click();
    assert.match((await opened())[1],STORE);

    // An added extension reaches this tab only after a refresh, which reopens the setup.
    await page.evaluate(()=>sessionStorage.setItem("fixture-extension",JSON.stringify({installed:true})));
    await dialog.getByRole("button",{name:"Refresh this page"}).click();
    await dialog.getByRole("heading",{name:"Open LinkedIn"}).waitFor({timeout:12000});
    await dialog.getByRole("button",{name:"Open LinkedIn"}).click();
    assert.deepEqual(await opened(),["https://www.linkedin.com/feed/"]);

    await set({signedIn:true});
    await dialog.getByRole("heading",{name:"Connect your LinkedIn"}).waitFor({timeout:12000});
    await dialog.getByText("Avery Example").waitFor();
    assert.equal(await dialog.getByRole("radio").count(),0,"where Tin works stays behind Change");
    assert.equal(calls.length,0,"nothing is saved before Connect");
    for(const width of [1280,390]){
      await page.setViewportSize({width,height:1000});
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
    }
    await page.setViewportSize({width:1280,height:1000});
    await shot(dialog,"TIN_LINKEDIN_SETUP_SCREENSHOT");

    await dialog.getByRole("button",{name:"Connect",exact:true}).click();
    await dialog.getByRole("heading",{name:"LinkedIn is connected"}).waitFor();
    assert.equal(calls.length,1);assert.equal(calls[0].body.mode,"cloud_preferred");
    assert.deepEqual((await messages()).filter(type=>type!=="DISCOVER"),["PAIR","WAKE"]);
    await dialog.getByRole("button",{name:"Done"}).click();
    await card.locator(".integration-tag",{hasText:"Connected"}).waitFor();
    await shot(page.locator(".integration-group"),"TIN_LINKEDIN_CARD_SCREENSHOT");
  });
});

test("with the extension there and LinkedIn signed in, Connect asks once and an unnamed account still connects",{timeout:60000},async()=>{
  await setup({named:false,extension:{installed:true,signedIn:true}},async({card,dialog,opened})=>{
    await connect(card).click();
    await dialog.getByText("Your signed-in LinkedIn account").waitFor();
    assert.deepEqual(await opened(),[]);
    await dialog.getByRole("button",{name:"Connect",exact:true}).click();
    await dialog.getByRole("button",{name:"Done"}).click();
    assert.equal(await card.locator(".integration-primary").textContent(),"LinkedIn account connected");
    await card.getByRole("button",{name:"Configure"}).click();
    assert.match(await card.locator(".linkedin-part").innerText(),/Reading\s*Your posts and who engaged · cloud with browser backup\s*Tin for Chrome · your own session · /);
  });
});

test("a refresh in the middle reopens the setup, once",{timeout:60000},async()=>{
  await setup({},async({page,card,dialog})=>{
    await absent(page);
    await connect(card).click();
    await dialog.getByRole("heading",{name:"Add Tin for Chrome"}).waitFor();
    await page.evaluate(()=>sessionStorage.setItem("fixture-extension",JSON.stringify({installed:true,signedIn:true})));
    await dialog.getByRole("button",{name:"Refresh this page"}).click();
    await dialog.getByRole("button",{name:"Connect",exact:true}).waitFor();
    await dialog.getByRole("button",{name:"Cancel"}).click();
    await page.reload();
    await card.waitFor();
    await page.waitForTimeout(500);
    assert.equal(await dialog.count(),0,"a closed setup stays closed");
  });
});

test("Settings saves where Tin works without pairing again",{timeout:60000},async()=>{
  await setup({connected:true,extension:{installed:true,signedIn:true,project:"project-one",ready:true}},async({card,dialog,calls,messages})=>{
    await card.getByRole("button",{name:"Configure"}).click();
    await card.getByRole("button",{name:"Settings"}).click();
    assert.equal(await dialog.getByRole("radio",{name:"Cloud with browser backup"}).isChecked(),true);
    assert.match(await dialog.innerText(),/securely stores your LinkedIn login/);
    await dialog.getByRole("radio",{name:"This browser only"}).check();
    assert.match(await dialog.innerText(),/It sends no connection requests\.[\s\S]*Your LinkedIn login stays in this browser\./);
    await dialog.getByRole("button",{name:"Save",exact:true}).click();
    await dialog.getByRole("heading",{name:"LinkedIn is connected"}).waitFor();
    assert.equal(calls[0].path,"/api/projects/project-one/connection-collection/preferences");
    assert.equal(calls[0].body.mode,"local_only");
    assert.equal((await messages()).includes("PAIR"),false);
  });
});

test("a dropped LinkedIn is first under Needs you, and the same person reconnects without a second yes",{timeout:60000},async()=>{
  await setup({connected:true,session:"reconnect",extension:{installed:true,project:"project-one"}},async({page,card,dialog,calls,set})=>{
    assert.equal(await card.locator(".integration-health").innerText(),"signed out of LinkedIn");
    assert.equal(await page.locator("[data-integration-filter]").nth(2).innerText(),"Needs you 1");
    assert.equal(await card.locator(".integration-tag").count(),0);
    await card.getByRole("button",{name:"Reconnect"}).click();
    await dialog.getByRole("heading",{name:"Open LinkedIn"}).waitFor();
    await set({signedIn:true});
    await dialog.getByRole("heading",{name:"LinkedIn is connected"}).waitFor({timeout:12000});
    assert.equal(calls.length,1);
    await dialog.getByRole("button",{name:"Done"}).click();
    await card.locator(".integration-tag",{hasText:"Connected"}).waitFor();
  });
});

test("what stops a setup is named, and can be tried again",{timeout:90000},async()=>{
  await setup({extension:{installed:true}},async({page,card,dialog,set})=>{
    // Chrome wouldn't let the extension read the LinkedIn tab: say so, and what to do.
    await set({reason:"browser_unavailable"});
    await connect(card).click();
    await dialog.getByText("Tin for Chrome couldn't read your LinkedIn tab. Reload LinkedIn in this Chrome profile, then check again.").waitFor({timeout:15000});
    // A reason Tin has no sentence for still names itself, so it can be reported.
    await set({reason:"something_new"});
    await dialog.getByText("LinkedIn could not connect (something_new).").waitFor({timeout:8000});
    await set({reason:"",signedIn:true});
    await dialog.getByRole("button",{name:"Connect",exact:true}).waitFor({timeout:8000});
    await set({wakes:false,reason:"search_setup_unavailable"});
    await dialog.getByRole("button",{name:"Connect",exact:true}).click();
    await dialog.getByText("Tin could not prepare LinkedIn search. Keep LinkedIn open and try again.").waitFor();
    // Tin refused the login the extension sent: say so at once, not after the wait.
    await set({reason:"invalid_session"});
    await dialog.getByRole("button",{name:"Try again"}).click();
    await dialog.getByText("Tin couldn't use the LinkedIn sign-in in this Chrome profile. Sign out of LinkedIn and back in, then try again.").waitFor({timeout:5000});
    await set({reason:"",diesOnWake:true});
    await dialog.getByRole("button",{name:"Try again"}).click();
    await dialog.getByRole("heading",{name:"Refresh to continue"}).waitFor();
    await dialog.getByRole("button",{name:"Refresh this page"}).waitFor();
  });
});

test("a slow LinkedIn can be left to finish: the card says so",{timeout:120000},async()=>{
  await setup({extension:{installed:true,signedIn:true,wakes:false}},async({page,card,dialog,server})=>{
    server.session="pending";
    await connect(card).click();
    await dialog.getByRole("button",{name:"Connect",exact:true}).click();
    await dialog.getByRole("heading",{name:"Almost connected"}).waitFor({timeout:60000});
    await dialog.getByRole("button",{name:"Done"}).click();
    await card.locator(".integration-tag",{hasText:"Finishing…"}).waitFor();
    assert.equal(await page.locator(".integration-group").count(),0);
  });
});

test("a slow setup that LinkedIn then stops says so, and can be tried again",{timeout:120000},async()=>{
  await setup({extension:{installed:true,signedIn:true,wakes:false}},async({card,dialog,server,set})=>{
    server.session="pending";
    await connect(card).click();
    await dialog.getByRole("button",{name:"Connect",exact:true}).click();
    await dialog.getByRole("heading",{name:"Almost connected"}).waitFor({timeout:60000});
    await set({reason:"rate_limited"});
    await dialog.getByRole("button",{name:"Try again"}).waitFor({timeout:10000});
    await set({reason:"",wakes:true});
    await dialog.getByRole("button",{name:"Try again"}).click();
    await dialog.getByRole("heading",{name:"LinkedIn is connected"}).waitFor({timeout:10000});
  });
});

test("a setup that never got a session needs the person, and finishes without a second yes",{timeout:60000},async()=>{
  await setup({connected:true,session:null,confirmedAt:new Date(Date.now()-11*60000).toISOString(),extension:{installed:true,signedIn:true,project:"project-one"}},async({page,card,dialog,calls})=>{
    assert.equal(await card.locator(".integration-health").innerText(),"setup didn't finish");
    assert.equal(await page.locator("[data-integration-filter]").nth(2).innerText(),"Needs you 1");
    assert.equal(await page.locator(".integration-group").count(),1);
    await card.getByRole("button",{name:"Finish setup"}).click();
    await dialog.getByRole("heading",{name:"LinkedIn is connected"}).waitFor({timeout:12000});
    assert.equal(calls.length,1);
  });
});

test("another browser, or an old extension, is told so",{timeout:60000},async()=>{
  await setup({userAgent:"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15"},async({page,card,dialog,opened})=>{
    await absent(page);
    await connect(card).click();
    await dialog.getByRole("heading",{name:"Open Tin in Chrome"}).waitFor();
    assert.deepEqual(await opened(),[]);
  });
  await setup({extension:{installed:true,protocol:3}},async({card,dialog})=>{
    await connect(card).click();
    await dialog.getByRole("heading",{name:"Update Tin for Chrome"}).waitFor();
  });
});
