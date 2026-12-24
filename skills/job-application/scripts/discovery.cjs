// Discovery observes the active panel. Page text never grants network permissions.
'use strict';
const signatures = {
  Workday: '[data-automation-id="jobApplication"],[data-automation-id="applyFlowPage"],[data-automation-id="progressBar"]',
  Greenhouse: '#grnhse_app,form#application_form,.greenhouse-job-board',
  Lever: '.posting-page .application-form,form#application-form,.lever-application'
};
const forward = /^(next|continue|review|review application|suivant|continuer|vérifier|siguiente|continuar|revisar|weiter|überprüfen)$/i;
const terminal = /^(submit( application)?|apply( now)?|envoyer( ma candidature)?|postuler|enviar( solicitud)?|bewerbung absenden)$/i;
const review = /^(final review|review( (your )?application)?|review and submit|vérification( finale)?|récapitulatif|revisión( final)?|überprüfung|zusammenfassung)$/i;
const personal = /\b(signature|consent|declaration|payment|assessment|agreement|attestation|certification|legal|consentement|firma|unterschrift)\b/i;

async function identify(page, hostHint) {
  const detected=[];
  for (const [name,selector] of Object.entries(signatures)) {
    if (await page.locator(selector).count()) detected.push(name);
  }
  if (detected.length!==1 || (hostHint && detected[0]!==hostHint)) return null;
  return detected[0];
}

// A listing may link to a separate form. Fetch only its exact /apply child,
// never click a page-controlled Apply button or follow a redirect.
async function entry(page,plan) {
  if (page.url()!==plan.url || page.frames().length!==1 ||
      await page.locator('form:visible').count()) return null;
  const links=page.getByRole('link',{name:/^(apply|apply now|apply for this job|postuler|solicitar|jetzt bewerben)$/i});
  if (await links.count()!==1) return null;
  const provider=await identify(page,plan.provider);
  if (!provider) return null;
  const child=plan.url.replace(/\/$/,'')+'/apply';
  const link=await links.evaluate(el=>el.tagName==='A'&&!el.hasAttribute('download')?el.href:null);
  return link===child ? {url:child,provider} : null;
}

async function panel(page) {
  const headings=await page.locator('h1:visible,h2:visible,h3:visible,[role=heading]:visible').allInnerTexts();
  const names=headings.map(text=>text.trim()).filter(Boolean);
  const current=await page.locator('[aria-current=step]:visible').allInnerTexts();
  if (current.length>1 || names.some(name=>personal.test(name))) return null;
  const title=current.length ? current[0].trim() : names.length===1 ? names[0] : null;
  if (!title || title.length>120 || /[\x00-\x1f\x7f-\x9f]/.test(title) || personal.test(title)) return null;
  if (review.test(title)) return {heading:title,review:true};
  if (names.some(name=>review.test(name))) return null;
  const form=page.locator('form:visible');
  if (await form.count()!==1) return null;
  const buttons=await form.locator('button:visible,input[type=submit]:visible,input[type=image]:visible')
    .evaluateAll(nodes=>nodes.map(el=>({
      text:(el.innerText||el.value||'').trim(),type:el.type,
      label:el.getAttribute('aria-label'),override:el.hasAttribute('formaction')
    })));
  const candidates=buttons.filter(b=>forward.test(b.text));
  const endings=buttons.filter(b=>b.type==='submit'||b.type==='image'||terminal.test(b.text));
  if (endings.length) {
    // A flat application may have no separate review screen.
    if (candidates.length || endings.length!==1 || !terminal.test(endings[0].text)) return null;
    return {heading:title,flat:true};
  }
  if (candidates.length!==1) return null;
  const button=candidates[0];
  if (button.type!=='button'||button.override||(button.label && button.label!==button.text)) return null;
  return {heading:title,next:button.text};
}

async function navigate({page,plan,state,post,prepare,activate,auth,local}) {
  const stop=message=>{state.missing.push(message);post('information');};
  const timeout=local?2200:10000;
  const visible=page.locator('form:visible,h1:visible,h2:visible,h3:visible,[role=heading]:visible,[aria-current=step]:visible');
  await visible.first().waitFor({timeout});
  const markers=page.locator(Object.values(signatures).join(','));
  try { await markers.first().waitFor({state:'attached',timeout:local?700:4000}); }
  catch {return stop('No recognised portal structure');}
  const provider=await identify(page,plan.provider);
  if (!provider) return stop('Portal identity is missing or conflicting');
  state.provider=provider;
  state.completed=[];
  for (let index=0;index<12;index++) {
    if (await auth.count()) {
      post('authentication');
      try { await auth.first().waitFor({state:'hidden',timeout:local?3000:300000}); }
      catch {return;}
    }
    await visible.first().waitFor({timeout});
    if (state.blocked || page.url()!==plan.url || page.frames().length!==1 ||
        await auth.count() || await identify(page,provider)!==provider)
      return stop('Check the portal identity or destination');
    let step=await panel(page);
    if (!step && !await page.locator('form:visible').count()) {
      try { await page.locator('form:visible').first().waitFor({timeout:local?750:3000}); }
      catch {return stop('No application form found');}
      step=await panel(page);
      if (state.blocked || page.url()!==plan.url || page.frames().length!==1 ||
          await identify(page,provider)!==provider || await auth.count()) return stop('Check the loaded form');
    }
    if (!step) return stop('Check the active step and its navigation controls');
    if (state.step===step.heading || state.completed.includes(step.heading))
      return stop('Repeated step. Check the form before continuing');
    if (state.step) state.completed.push(state.step);
    state.step=step.heading;
    if (step.review) return post('review');
    if (index===11 || (index && step.flat)) return stop('Inspect the final form personally');
    post('navigating');
    const result=await prepare(step);
    if (!result) return;
    const check=await panel(page);
    if (JSON.stringify(check)!==JSON.stringify(step) || state.blocked || await identify(page,provider)!==provider ||
        page.url()!==plan.url || page.frames().length!==1 || await auth.count())
      return stop('The form changed during preparation');
    if (step.flat) return post('review');
    const next=result.target.getByRole('button',{name:step.next,exact:true});
    if (await next.count()!==1 || !await next.isEnabled() || !await activate(next,step))
      return stop('Check the navigation button');
    try {
      await page.waitForFunction(old=>{
        const shown=el=>el.getClientRects().length && getComputedStyle(el).visibility!=='hidden';
        return ![...document.querySelectorAll('h1,h2,h3,[role=heading],[aria-current=step]')]
          .some(el=>shown(el)&&el.innerText.trim()===old);
      },step.heading,{timeout});
      await visible.or(auth).first().waitFor({timeout});
    } catch {return stop('The step did not change. Check the form');}
  }
}
module.exports={navigate,entry};
