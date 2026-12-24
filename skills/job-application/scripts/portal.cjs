// Native HTML forms with optional explicitly mapped, in-page wizard steps.
// Only verified type=button navigation controls may be activated.
'use strict';
const { createInterface } = require('node:readline');
const discovery=require('./discovery.cjs');
const { chromium } = require('playwright');
const input = createInterface({input:process.stdin})[Symbol.asyncIterator]();
const read = async () => JSON.parse((await input.next()).value);
const emit = value => process.stdout.write(JSON.stringify(value)+'\n');
// Pair each acknowledgement with its reservation even during concurrent handoffs.
let reservations=Promise.resolve();
function reserve(event) {
  const task=reservations.then(async()=>{emit(event);return (await read()).reserved;});
  reservations=task.catch(()=>false);
  return task;
}
const normalized = value => value.trim().toLowerCase().replace(/\s+/g,' ').replace(/[\s*:]+$/,'');
const labels = {
  name:['full name','nom complet','nombre completo','vollständiger name'],
  first_name:['first name','given name','prénom','nombre','vorname'],
  last_name:['last name','family name','surname','nom de famille','apellidos','nachname'],
  email:['email','email address','e-mail','adresse e-mail','courriel','correo electrónico','e-mail-adresse'],
  phone:['phone','phone number','téléphone','teléfono','telefon'],
  city:['city','ville','ciudad','stadt'],
  country:['country','pays','país','land'],
  portfolio:['portfolio','portfolio url'],
  linkedin:['linkedin url','linkedin profile'],
  cv:['cv','resume','résumé','resume/cv','curriculum vitae','lebenslauf','currículum'],
  letter:['cover letter','lettre de motivation','carta de presentación','anschreiben']
};
const sensitive = /\b(password|passcode|captcha|otp|signature|certify|consent|declaration|agree|legal|citizen|disability|gender|ethnicity|veteran|authorization|authorisation|visa|attest|mot de passe|contraseña|passwort)\b/i;

async function documentPDF(browser, text) {
  const page=await browser.newPage({javaScriptEnabled:false});
  try {
    const safe=text.replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');
    await page.setContent('<meta charset="utf-8"><style>body{font:12pt/1.5 Arial,sans-serif;white-space:pre-wrap;overflow-wrap:anywhere;color:#162f31}</style><body dir="auto">'+safe+'</body>');
    return await page.pdf({format:'A4',margin:{top:'22mm',bottom:'22mm',left:'22mm',right:'22mm'}});
  } finally { await page.close(); }
}

function singleFile(request, file) {
  const type=request.headers()['content-type']||'';
  const boundary=type.match(/^multipart\/form-data;\s*boundary=([a-zA-Z0-9_-]+)$/i)?.[1];
  const data=request.postDataBuffer();
  if(!boundary || !data) return false;
  const offset=data.indexOf('\r\n\r\n');
  if(offset<0 || offset>1024) return false;
  const header=data.subarray(0,offset).toString();
  const suffix=Buffer.from('\r\n--'+boundary+'--\r\n');
  return header.startsWith('--'+boundary+'\r\n') &&
    header.split('\r\n').length===3 &&
    header.includes('filename="'+file.name+'"') &&
    data.subarray(offset+4).equals(Buffer.concat([file.buffer,suffix]));
}

async function inspect(control) {
  return control.evaluate(el=>{
    const source=el.labels?.[0]?.cloneNode(true);
    source?.querySelectorAll('input,select,textarea,button').forEach(child=>child.remove());
    const label=source?.textContent || el.getAttribute('aria-label') ||
      document.getElementById(el.getAttribute('aria-labelledby'))?.innerText || el.name || '';
    return {label:label.trim(),type:el.type,required:el.required || el.getAttribute('aria-required')==='true',
      disabled:el.disabled||el.readOnly,accept:el.accept||'',value:el.value,
      valid:el.validity.valid,checked:el.checked};
  });
}

// The page cannot select a destination or add fields to a draft request.
async function draftBody(target, draft, filled) {
  const matches=await target.evaluate((form,url)=>
    form.hasAttribute('action') && form.method==='post' && new URL(form.getAttribute('action'),form.baseURI).href===url &&
    form.enctype==='application/x-www-form-urlencoded',draft.url);
  if(!matches || filled.length!==Object.keys(draft.fields).length) return null;
  const body=Object.create(null);
  for(const {control,key,value} of filled) {
    const name=await control.getAttribute('name');
    if(!name || !Object.hasOwn(draft.fields,name) || draft.fields[name]!==key ||
       Object.hasOwn(body,name) || await control.inputValue()!==value) return null;
    body[name]=value;
  }
  if(draft.csrf) {
    const token=await target.evaluate((form,name)=>{
      const input=form.elements.namedItem(name);
      return input?.type==='hidden' && !input.disabled ? input.value : null;
    },draft.csrf);
    if(!token || token.length>4096) return null;
    body[draft.csrf]=token;
  }
  return body;
}

async function exchangeDraft(context, draft, body, source) {
  const options={maxRedirects:0,maxRetries:0,timeout:10000};
  let response=await context.request.post(draft.url,{
    ...options,form:body,headers:{Origin:new URL(source).origin,Referer:source}
  });
  // Inspect each Location before issuing a fresh GET. Never replay the POST.
  for(const expected of draft.redirects) {
    const location=response.headers().location;
    if(![302,303].includes(response.status()) || !location ||
       new URL(location,response.url()).href!==expected) throw Error('Unexpected draft redirect');
    await response.dispose();
    response=await context.request.get(expected,options);
  }
  if(response.status()!==200 || !/^text\/html(?:;|$)/i.test(response.headers()['content-type']||'') ||
     response.headers()['content-disposition'] || response.headers().refresh)
    throw Error('Unexpected draft destination');
  return response;
}

async function session(browser, plan, local) {
  const context=await browser.newContext({serviceWorkers:'block',acceptDownloads:false});
  let expectedUrl=plan.url, destination=null;
  const origin=new URL(plan.url).origin;
  const state={id:plan.id,revision:plan.revision,filled:[],attached:[],uploaded:[],consents:[],missing:[],blocked:0};
  const post=stage=>{emit({...state,stage});};
  let sealed=false, authenticating=false, active=null;
  await context.routeWebSocket('**/*',ws=>ws.close());
  await context.route('**/*',async route=>{
    const request=route.request();
    const url=new URL(request.url());
    // Render the already checked HTML exactly once without a second network GET.
    if(destination && request.method()==='GET' && request.url()===expectedUrl &&
       request.isNavigationRequest() && request.frame()===page.mainFrame()) {
      const response=destination;
      destination=null;
      return route.fulfill({response});
    }
    const login=authenticating && !local && plan.login_url && request.url()===plan.login_url &&
      request.method()==='POST' && request.isNavigationRequest();
    const allowedLoad=!plan.auto || !request.isNavigationRequest() ||
      (request.frame()===page.mainFrame() && request.url()===expectedUrl);
    if(!sealed && allowedLoad && url.origin===origin && (request.method()==='GET' || login)) {
      try {
        const response=await route.fetch({maxRedirects:0,timeout:15000});
        if(response.status()<300 || response.status()>=400) return await route.fulfill({response});
      } catch { /* Fail closed on a navigation error. */ }
    }
    const task=active;
    if(task && !task.used && request.url()===task.url && request.method()==='POST' &&
       request.resourceType()==='fetch' && singleFile(request,task.file)) {
      task.used=true;
      try {
        const response=await route.fetch({maxRedirects:0,timeout:10000});
        const result=await response.json();
        if(response.ok() && response.status()!==202 && result.uploaded===true) {
          state.uploaded.push(task.kind);
          await route.fulfill({response});
          task.finish(true);
          return;
        }
      } catch { /* Ambiguous uploads are never retried. */ }
      task.finish(false);
    }
    state.blocked++;
    await route.abort().catch(()=>{});
  });
  const page=await context.newPage();
  page.setDefaultTimeout(5000);
  if(local) {
    // Count DOM attempts as well as requests, even when network guards intervene.
    await page.addInitScript(()=>{
      window.fixtureAudit={clicks:0,submits:0,unsafe:0};
      window.addEventListener('click',e=>{
        const button=e.target.closest('button,input[type=submit]');
        if(button) window.fixtureAudit.clicks++;
        if(button?.type==='submit') window.fixtureAudit.unsafe++;
      },true);
      window.addEventListener('submit',()=>window.fixtureAudit.submits++,true);
    });
  }
  const guard=()=>{
      window.addEventListener('submit',event=>{event.preventDefault();event.stopImmediatePropagation();},true);
      window.addEventListener('keydown',event=>{if(event.key==='Enter')event.preventDefault();},true);
  };
  async function auditPage() {
    if(!local) return;
    const audit=await page.evaluate(()=>window.fixtureAudit);
    if(audit.unsafe || audit.submits || audit.clicks>(plan.auto?11:Math.max(0,plan.steps.length-1)))
      throw Error('Unexpected form action in browser fixture');
  }
  page.on('dialog',dialog=>dialog.dismiss());
  try {
    await page.goto(plan.url,{waitUntil:'domcontentloaded',timeout:20000});
    if(plan.auto) {
      const entry=await discovery.entry(page,plan);
      if(entry) {
        expectedUrl=entry.url;
        plan.provider=entry.provider;
        await page.goto(expectedUrl,{waitUntil:'domcontentloaded',timeout:20000});
      }
    }
    const auth=page.locator('input[type=password]:visible,input[autocomplete=one-time-code]:visible,[data-auth-required]:visible');
    if(await auth.count()) {
      post('authentication');
      authenticating=true;
      try {
        await auth.first().waitFor({state:'hidden',timeout:local?3000:300000});
        await page.waitForURL(expectedUrl,{timeout:local?3000:300000});
      } catch {return;} finally {authenticating=false;}
    }
    sealed=true;
    await page.evaluate(guard);
    await page.addInitScript(guard);
    async function prepare(step) {
      const formId=step.form_id || plan.form_id;
      const documents=plan.steps.length ?
        Object.fromEntries((step.documents||[]).map(key=>[key,plan.documents[key]])) : plan.documents;
      await page.locator('form:visible').first().waitFor();
      const form=formId ? page.locator('form').filter({visible:true}) : page.locator('form:visible');
      const forms=await form.all();
      const matches=[];
      for(const entry of forms)
        if(!formId || await entry.getAttribute('id')===formId) matches.push(entry);
      if(matches.length!==1 || page.url()!==expectedUrl || page.frames().length!==1 || await auth.count()) {
        state.missing.push('Verify the application form and destination');
        return post('information');
      }
      const target=matches[0];
      const names=new Map();
      for(const [key,variants] of Object.entries(labels)) for(const label of variants) names.set(label,key);
      for(const [label,key] of Object.entries(plan.labels)) names.set(normalized(label),key);
      const fields=target.locator('input,textarea,select');
      const files=[],filled=[],seen=new Set();
      for(const control of await fields.all()) {
        if(!await control.isVisible()) continue;
        const meta=await inspect(control);
        if(meta.disabled || ['button','submit','image','reset','hidden'].includes(meta.type)) continue;
        const label=meta.label.replace(/[\s*]+$/,'');
        const key=names.get(normalized(label));
        const title=label.replace(/[\x00-\x1f\x7f-\x9f]/g,' ')||'Unlabelled field';
        if(meta.type==='file') {
          if(key && Object.hasOwn(documents,key) && !meta.value && !sensitive.test(label))
            files.push({control,key,meta});
          else if(meta.required && !meta.value) state.missing.push(title);
          continue;
        }
        if(['checkbox','radio'].includes(meta.type)) {
          // Record choices separately per vacancy. Never check a box or accept terms.
          const marketing=/newsletter|marketing|publicité|boletín|werbung/i.test(title);
          const terms=await control.evaluate(el=>[...(el.labels||[])].map(l=>l.textContent.trim()).join(' ').slice(0,1000));
          state.consents.push({question:title,terms,required:meta.required,checked:meta.checked,marketing,step:state.step});
          if(marketing && meta.checked) state.missing.push('Verify preselected marketing · '+title);
          else if(meta.required && !meta.checked) state.missing.push(title);
          continue;
        }
        const value=key ? plan.values[key] : Object.hasOwn(plan.answers,label) ? plan.answers[label] : null;
        if(!value || sensitive.test(label) || !['text','email','tel','url','textarea','select-one','number','date'].includes(meta.type)) {
          if(meta.required && !meta.value) state.missing.push(title);
          continue;
        }
        if(step.draft && !Object.values(step.draft.fields).includes(key||label)) {
          if(meta.required && !meta.value) state.missing.push('Verify draft permission for '+title);
          continue;
        }
        if(meta.value) {
          if(meta.value!==value && !(meta.type==='select-one' && await control.locator('option:checked').innerText()===value))
            state.missing.push(title+' (existing answer)');
          else if(step.draft || plan.auto) filled.push({control,key:key||label,value:meta.value});
          continue;
        }
        if(page.url()!==expectedUrl || seen.has(key||label)) {
          state.missing.push(title+' (ambiguous)');
          continue;
        }
        seen.add(key||label);
        try {
          if(meta.type==='select-one') await control.selectOption({label:value});
          else await control.fill(value);
          const updated=await inspect(control);
          if(!updated.valid || (meta.type!=='select-one' && updated.value!==value)) throw Error();
          state.filled.push(key||'screening');
          filled.push({control,key:key||label,value:updated.value});
        } catch { state.missing.push(title); }
      }
      if(plan.auto && files.some(f=>state.attached.includes(f.key) || state.uploaded.includes(f.key)))
        state.missing.push('Verify repeated attachment field');
      for(const key of (plan.auto?new Set(files.map(f=>f.key)):Object.keys(documents)))
        if(files.filter(f=>f.key===key).length!==1) state.missing.push('Verify '+key+' attachment field');
      if(!filled.length && !files.length && !state.missing.length)
        state.missing.push('Verify the fields and approved labels');
      if(state.missing.length) {
        post('information');
        if(step.draft || state.missing.some(x=>x.startsWith('Verify '))) return;
        await target.evaluate(el=>el.scrollIntoView());
        // Leave existing answers intact and resume only after required inputs are valid.
        if(state.missing.some(x=>x.includes('(existing')||x.includes('(ambiguous'))) return;
        try {
          await page.waitForFunction(form=>Array.from(form.elements).every(el=>
            el.type==='file' || el.disabled || (el.validity?.valid!==false &&
            (el.getAttribute('aria-required')!=='true' || !!el.value))),
            await target.elementHandle(),{timeout:local?3000:300000});
        } catch {return;}
        state.missing=[];
      }
      for(const {control,key,meta} of files) {
        if(page.url()!==expectedUrl || (await inspect(control)).value) return post('upload_blocked');
        const pdf=!meta.accept || /(?:\.pdf|application\/pdf|\*\/\*)/i.test(meta.accept);
        if(!pdf && !/(?:\.txt|text\/plain)/i.test(meta.accept)) return post('upload_blocked');
        const text=documents[key];
        const file={name:(key==='cv'?'CV':'Cover-letter')+(pdf?'.pdf':'.txt'),
                    mimeType:pdf?'application/pdf':'text/plain',buffer:pdf?await documentPDF(browser,text):Buffer.from(text)};
        let response;
        if(plan.uploads[key]) {
          if(!await reserve({...state,stage:'uploading',kind:key})) return post('upload_blocked');
          response=new Promise(finish=>{active={finish,kind:key,url:plan.uploads[key],file};});
        }
        await control.setInputFiles(file);
        const selected=await control.evaluate(el=>el.files[0]?.name);
        if(selected===file.name) state.attached.push(key);
        if(response) {
          const success=await Promise.race([response,new Promise(resolve=>setTimeout(()=>resolve(false),12000).unref())]);
          active=null;
          if(!success) return post('upload_blocked');
        } else if(!selected) return post('upload_blocked');
      }
      for(const {control,value} of filled)
        if(await control.inputValue()!==value) state.missing.push('Recheck a changed answer');
      if(page.url()!==expectedUrl || !await target.evaluate(el=>el.checkValidity())) state.missing.push('Verify required fields');
      if(state.missing.length) return post('information');
      if(state.blocked) return post('upload_blocked');
      return {target,filled};
    }

    async function activate(next,step) {
      // Validate and activate the same element synchronously. A re-render
      // between separate automation calls could otherwise replace its action.
      return next.evaluate((el,{text,url,draft})=>{
        if(location.href!==url || el.tagName!=='BUTTON' || el.type!=='button' ||
           el.matches(':disabled') || el.innerText.trim()!==text || !el.getClientRects().length ||
           el.closest('a') || ['formaction','formmethod','formtarget','form','popovertarget','commandfor']
             .some(attr=>el.hasAttribute(attr))) return false;
        if(!draft) el.click();
        return true;
      },{text:step.next,url:expectedUrl,draft:!!step.draft});
    }

    if(plan.auto) {
      await discovery.navigate({page,plan:{...plan,url:expectedUrl},state,post,prepare,activate,auth,local});
      return;
    }
    if(!plan.steps.length) {
      if(await prepare({})) post('review');
      return;
    }
    const stop=reason=>{state.missing.push(reason);post('information');};
    const heading=step=>page.getByRole('heading',{name:step.heading,exact:true});
    const review=heading(plan.steps.at(-1));
    state.completed=[];
    state.draftSteps=[];
    let pendingDraft=false;
    for(const step of plan.steps) {
      const current=heading(step);
      try {
        const timeout=local?2500:10000;
        await current.or(auth).first().waitFor({timeout});
        if(await auth.count()) {
          post('authentication');
          try { await auth.first().waitFor({state:'hidden',timeout:local?3000:300000}); }
          catch {return;}
        }
        await current.waitFor({timeout});
      } catch {
        return stop(state.blocked?'Blocked a request during navigation':'Expected step · '+step.heading);
      }
      if(page.url()!==expectedUrl || page.frames().length!==1 || state.blocked ||
         await current.count()!==1 || await auth.count() ||
         (await Promise.all(plan.steps.map(s=>heading(s).count()))).reduce((a,b)=>a+b,0)!==1)
        return stop('Check the portal transition');
      if(pendingDraft) {
        state.draftSteps.push(state.step);
        pendingDraft=false;
      }
      if(state.step) state.completed.push(state.step);
      state.step=step.heading;
      if(step.review) {
        // The terminal step has no form processing and no navigation path.
        return post('review');
      }
      post('navigating');
      const prepared=await prepare(step);
      if(!prepared) return;
      const {target,filled}=prepared;
      const next=target.getByRole('button',{name:step.next,exact:true});
      if(await next.count()!==1 || !await next.isEnabled() ||
         !await current.isVisible() || await review.count() || state.blocked ||
         page.url()!==expectedUrl || page.frames().length!==1 || await auth.count())
        return stop('Verify the next control and current step');
      const advanced=await activate(next,step);
      if(!advanced) return stop('Navigation requires a dedicated non-submit button');
      if(step.draft) {
        const body=await draftBody(target,step.draft,filled);
        if(!body || state.blocked || page.url()!==expectedUrl || !await current.isVisible())
          return stop('Check the draft action and permitted fields');
        await auditPage();
        // Reserve durably before any network action, including a failed attempt.
        if(!await reserve({...state,stage:'saving',kind:'draft-'+state.completed.length}))
          return stop('Inspect the previous draft attempt');
        try {
          const response=await exchangeDraft(context,step.draft,body,expectedUrl);
          if(state.blocked || page.url()!==expectedUrl) throw Error();
          expectedUrl=step.draft.redirects.at(-1);
          destination=response;
          await page.goto(expectedUrl,{waitUntil:'domcontentloaded',timeout:15000});
          if(destination || page.url()!==expectedUrl) throw Error();
          pendingDraft=true;
        } catch {
          destination=null;
          return stop('Draft outcome uncertain. Inspect the portal before retrying');
        }
      }
    }
  } catch {
    if(!active) state.missing.push('Check the portal page and permissions');
    post(active?'upload_blocked':'information');
  } finally {
    await auditPage();
  }
}

(async()=>{
  const {plans,local}=await read();
  const browser=await chromium.launch({headless:local,executablePath:process.env.CHROME});
  try {
    const queue=plans.values();
    await Promise.all(Array.from({length:Math.min(6,plans.length)},async()=>{
      for(const plan of queue) await session(browser,plan,local);
    }));
    if(!local) {
      process.stderr.write('Review the open forms. Close the browser to finish. No application was submitted.\n');
      await new Promise(resolve=>{
        const pages=browser.contexts().flatMap(c=>c.pages());
        let count=pages.length;
        if(!count) resolve();
        pages.forEach(p=>p.once('close',()=>{if(!--count) resolve();}));
        browser.once('disconnected',resolve);
      });
    }
  } finally {await browser.close();input.return();}
})().catch(()=>{process.stderr.write('Portal browser unavailable. Check installation.\n');process.exitCode=1;}).finally(()=>process.stdin.destroy());
