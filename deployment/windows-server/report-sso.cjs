'use strict';
const hub='https://tg-knowledge-hub.toyoda-gosei.cloud';
const botPath='/bot/01M6MJE9D9X51ZEYCTMZ2F069G';
const fail=code=>Object.assign(new Error(code),{safeCode:code});

// Normal navigation from the same member's verified work browser. No form input,
// storage inspection, copying of session cookies, or export of provider sessions.
async function probe(page,email) {
  await page.setViewportSize({width:1440,height:900});
  let clicked=false,selected=false;
  await page.goto(hub+botPath,{waitUntil:'domcontentloaded',timeout:35000});
  const until=Date.now()+55000;
  while(Date.now()<until){
    const address=new URL(page.url());
    if(address.origin===hub && address.pathname===botPath && await page.locator('textarea:visible').count()){
      const menu=page.getByRole('button',{name:/^Menu$/i}).first();
      let memberVisible=false,switcher=false;
      await menu.waitFor({timeout:6000}).catch(()=>{});
      if(await menu.isVisible()){
        const identity=page.getByText(email,{exact:true});
        const visibleBefore=await identity.filter({visible:true}).count();
        await menu.click();
        const signOut=page.getByText(/サインアウト|ログアウト|Sign out/i).first();
        await signOut.waitFor({timeout:5000}).catch(()=>{});
        switcher=await signOut.isVisible();
        memberVisible=!visibleBefore && await identity.filter({visible:true}).count()===1;
        await page.keyboard.press('Escape');
        if(await signOut.isVisible())await menu.click();
      }
      if(!switcher||!memberVisible)throw fail('REPORT_ACCOUNT_UNVERIFIED');
      return;
    }
    if(address.origin===hub&&!clicked){
      const sign=page.getByRole('button',{name:/^サインイン$|^Sign in$/i});
      if(await sign.isVisible()){await sign.click();clicked=true;}
    }
    if(address.hostname==='login.microsoftonline.com'){
      if(!selected){
        const account=page.getByText(email,{exact:true});
        if(await account.count()===1&&await account.isVisible()&&
          await page.getByText(/アカウントを選択|Pick an account/i).first().isVisible()){
          await account.click();selected=true;
        }
      }
      if(await page.locator('input[type=password]:visible,input[type=email]:visible,input[autocomplete=one-time-code]:visible').count())
        throw fail('REPORT_AUTH_REQUIRED');
    }
    await page.waitForTimeout(500);
  }
  throw fail('REPORT_AUTH_REQUIRED');
}
const conversationUrl = value => typeof value==='string' && /^https:\/\/tg-knowledge-hub\.toyoda-gosei\.cloud\/[0-9A-HJKMNP-TV-Z]{26}$/.test(value);
const normalize = value => value.replace(/\s+/g,'');
const answerBox = page => page.locator('.prose').last();
async function openVerified(page,email){
  await probe(page,email);
  // A fresh SAML return can show the editor before the selected bot is hydrated.
  await page.goto(hub+botPath,{waitUntil:'domcontentloaded',timeout:25000});
  await page.locator('textarea:visible').first().waitFor({timeout:15000});
  await page.getByText(/内装製品企画アイデア出しBOT/).last().waitFor({state:'attached',timeout:12000});
}
function createdAt(url){
  const code=new URL(url).pathname.slice(1,11);
  return [...code].reduce((n,c)=>n*32+'0123456789ABCDEFGHJKMNPQRSTVWXYZ'.indexOf(c),0);
}
async function conversationFor(page,prompt,sentAt){
  const check=await page.context().newPage();
  try{
    await check.setViewportSize({width:1440,height:900});
    await check.goto(hub+botPath,{waitUntil:'domcontentloaded'});
    await check.locator('textarea:visible').first().waitFor({timeout:15000});
    await check.locator('a[href^="/0"]').first().waitFor({state:'attached',timeout:6000}).catch(()=>{});
    const recent=check.locator('a[href]');
    const canonical=async()=>[...new Set(await recent.evaluateAll(links=>links.map(link=>link.href)))].filter(conversationUrl);
    const when=Date.parse(sentAt);
    const near=urls=>urls.filter(url=>Math.abs(createdAt(url)-when)<5*60000).sort((a,b)=>Math.abs(createdAt(a)-when)-Math.abs(createdAt(b)-when));
    const initial=await canonical();
    let urls=near(initial);
    if(!urls.length){
      const all=check.getByRole('button',{name:'全て見る',exact:true});
      if(await all.count())await all.last().click();
      await check.waitForTimeout(1200);
      const more=await canonical();urls=near(more);
    }
    for(const url of urls){
      await check.goto(url,{waitUntil:'domcontentloaded'});
      const rows=check.locator('.prose');
      await rows.first().waitFor({timeout:6000}).catch(()=>{});
      if(await check.waitForFunction(expected=>document.body.innerText.replace(/\s+/g,'').includes(expected),
          normalize(prompt),{timeout:3500}).then(()=>true,()=>false))return url;
    }
    throw fail('RESULT_UNCONFIRMED');
  }finally{await check.close();}
}
async function citation(page,marker){
  const anchor=answerBox(page).locator('sup a:not(.cursor-not-allowed)').filter({hasText:new RegExp('^\\['+marker.slice(1,-1)+'\\]$')}).first();
  await anchor.click({timeout:8000});
  const label=page.locator('span:visible').filter({hasText:/^[^<>\n]{1,350}\.(?:pdf|xlsx|pptx|docx)(?:\s*[（(]p\.\s*\d+[）)])?$/i}).last();
  const match=(await label.innerText({timeout:8000})).trim().match(/^(.+\.(?:pdf|xlsx|pptx|docx))(?:\s*[（(]p\.\s*(\d+)[）)])?$/i);
  if(!match)throw fail('REPORT_SOURCE_UNAVAILABLE');
  return {label,ref:{marker,document:match[1],page:match[2]&&/\.pdf$/i.test(match[1])?Number(match[2]):null}};
}
async function savedAnswer(page,prompt,valid,update,sentAt){
  const url=await conversationFor(page,prompt,sentAt);
  valid();update({reportConversation:url,status:'checking'});
  await page.goto(url,{waitUntil:'domcontentloaded'});
  const saved=answerBox(page);
  await saved.waitFor({timeout:12000});
  const question=prompt.split('\n質問：').at(-1);
  let prior='',since=Date.now();
  const until=Date.now()+22000;
  while(Date.now()<until){
    valid();
    const text=(await saved.innerText()).trim();
    if(text!==prior){prior=text;since=Date.now();}
    if(/[\p{L}\p{N}]/u.test(text)&&!text.includes(prompt)&&!text.includes('質問：'+question)&&Date.now()-since>3500){
      const anchors=saved.locator('sup a');
      if(await anchors.count())await saved.locator('sup a:not(.cursor-not-allowed)').first().waitFor({timeout:12000});
      const markers=[...new Set(await anchors.allTextContents())].map(s=>s.trim()).filter(s=>/^\[\d+\]$/.test(s));
      const refs=[];
      for(const marker of markers.slice(0,12)){
        if(marker!==markers[0])await page.goto(url,{waitUntil:'domcontentloaded'});
        try{
          const {ref}=await citation(page,marker);refs.push(ref);
        }catch{/* The saved conversation remains available for unsupported citations. */}
      }
      valid();return {answer:text,reportConversation:url,reportRefs:refs,unresolvedReportRefs:markers.length-refs.length};
    }
    await page.waitForTimeout(500);
  }
  throw fail('RESULT_UNCONFIRMED');
}
async function ask(page,email,prompt,valid,update,previousSentAt){
  await openVerified(page,email);
  if(previousSentAt)return savedAnswer(page,prompt,valid,update,previousSentAt);
  const editor=page.locator('textarea:visible');
  if(await editor.count()!==1||await editor.inputValue()||await page.locator('.prose').count())throw fail('SEND_NOT_READY');
  await editor.fill(prompt);
  const send=page.locator('button.bg-aws-sea-blue-light').filter({has:page.locator('svg[viewBox="0 0 256 256"]')});
  await send.click({trial:true,timeout:8000});
  if(await editor.inputValue()!==prompt||page.url()!==hub+botPath)throw fail('SEND_NOT_READY');
  const sentAt=new Date().toISOString();
  valid();update({status:'sending',sendAttemptCount:1,sentAt});
  await send.click({timeout:10000});update({status:'submitted'});
  let previous='',since=Date.now();
  const until=Date.now()+150000;
  while(Date.now()<until){
    valid();await page.waitForTimeout(750);
    const box=answerBox(page),text=await box.count()?(await box.innerText()).trim():'';
    if(text!==previous){previous=text;since=Date.now();continue;}
    if(!/[\p{L}\p{N}]/u.test(text)||normalize(text)===normalize(prompt)||Date.now()-since<4500)continue;
    const markers=[...new Set(await box.locator('sup a:not(.cursor-not-allowed)').allTextContents())].map(x=>x.trim()).filter(x=>/^\[\d+\]$/.test(x));
    if(!markers.length&&Date.now()-since<14000)continue;
    return savedAnswer(page,prompt,valid,update,sentAt);
  }
  return savedAnswer(page,prompt,valid,update,sentAt);
}
function documentUrl(raw,ref){
  try{
    const u=new URL(raw);
    const parts=decodeURIComponent(u.pathname).split('/');
    if(u.origin!=='https://s3.amazonaws.com'||u.username||u.password||parts.includes('..')||
        !/\.(?:pdf|xlsx|pptx|docx)$/i.test(ref.document)||
        parts.slice(1,5).join('/')!=='prod-tgrag-app-document-bucket/ie-dev/iid-consultant/内装開発技術報告書'||
        parts.at(-1)!==ref.document||!u.searchParams.get('X-Amz-Signature'))return null;
    u.hash=Number.isSafeInteger(ref.page)&&ref.page>0?'page='+ref.page:'';return u.href;
  }catch{return null;}
}
async function openSource(page,email,job,index,valid){
  const wanted=job.reportRefs?.[index];
  if(!wanted||!conversationUrl(job.reportConversation))throw fail('NOT_FOUND');
  await openVerified(page,email);valid();
  await page.goto(job.reportConversation,{waitUntil:'domcontentloaded',timeout:20000});
  const {label,ref}=await citation(page,wanted.marker);
  if(ref.page!==wanted.page||ref.document!==wanted.document)throw fail('REPORT_SOURCE_UNAVAILABLE');
  let signed=null;
  await page.context().route('https://s3.amazonaws.com/prod-tgrag-app-document-bucket/**',async route=>{
    signed=documentUrl(route.request().url(),ref);await route.abort();
  });
  valid();await label.click();
  const until=Date.now()+10000;
  while(!signed&&Date.now()<until)await page.waitForTimeout(150);
  valid();if(!signed)throw fail('REPORT_SOURCE_UNAVAILABLE');
  return signed;
}
module.exports={ask,openVerified,openSource,documentUrl};
