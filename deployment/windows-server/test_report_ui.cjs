'use strict';
// Isolated Edge fixture. It never connects a real account or submits a real question.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {createRequire} = require('node:module');
const engine = path.join(process.env.LOCALAPPDATA,'DailyNewsRuntime/exabase/engine/playwright_engine.js');
const {chromium} = createRequire(engine)('playwright-core');
const script = fs.readFileSync(path.join(__dirname,'../../dailynews_copilot_companion.js'),'utf8');
async function verify(browser,trusted){
  const ctx=await browser.newContext();
  try{
    const site='http://ieweb01', member={id:1,email:'test@example.invalid'};
    const conversation='https://tg-knowledge-hub.toyoda-gosei.cloud/'+'0'.repeat(26);
    const id='a'.repeat(64), failed='b'.repeat(64), obsolete='c'.repeat(64);
    const input={scope:'report',question:'照明の評価方法は？'};
    const records=[obsolete,failed,id].map(id=>({id,input}));
    const refs=[{marker:'[2]',document:'照明.pdf',page:4},{marker:'[1]',document:'材料.pdf',page:24}];
    let done=false,posts=0,reads=[],probe=0,delayRead,answerRead;
    const shell=`<!doctype html><html lang="ja"><meta charset="utf-8"><body><script>
      window.DAILYNEWS_CONFIG={id:'interior'};window.dailyNewsAccount={ready:true,user:${JSON.stringify(member)}};
      sessionStorage.setItem('dailynews-copilot-companion:interior:1:test@example.invalid',${JSON.stringify(JSON.stringify({open:true,reports:true,records}))});
      </script><script src="/companion.js"></script></body></html>`;
    await ctx.route('**/*',async route=>{
      const req=route.request(),u=new URL(req.url());
      if(u.href==='https://ieweb01/health'){
        probe++;assert.equal(req.method(),'HEAD');assert.ok(!req.headers().cookie);
        return trusted?route.fulfill({status:200,headers:{'access-control-allow-origin':site}}):route.abort();
      }
      if(u.origin!==site)return route.abort();
      if(u.pathname==='/')return route.fulfill({contentType:'text/html; charset=utf-8',body:shell});
      if(u.pathname==='/companion.js')return route.fulfill({contentType:'text/javascript',body:script});
      if(u.pathname==='/api/auth/me')return route.fulfill({json:{user:member}});
      if(u.pathname==='/api/copilot/account')return route.fulfill({json:{connected:true,email:member.email}});
      if(u.pathname==='/api/copilot/questions'){
        posts++;assert.deepEqual(req.postDataJSON(),input);
        return route.fulfill({json:{job:{id:failed,scope:'report',status:'submitted',sendAttemptCount:1}}});
      }
      if(u.pathname.startsWith('/api/copilot/jobs/')){
        const jobId=u.pathname.split('/').at(-1);reads.push(jobId);
        if(jobId===obsolete)return route.fulfill({status:404,json:{error:{code:'NOT_FOUND'}}});
        if(jobId===failed)return route.fulfill({json:{job:{id:failed,scope:'report',status:'error',code:'CONNECTION_FAILED',sendAttemptCount:0}}});
        assert.equal(jobId,id);
        if(delayRead){answerRead();await delayRead;}
        const job=done?{status:'done',answer:'二つの報告です[1][2]。再引用[2]。不明[99]。',reportRefs:refs,reportConversation:conversation}:{status:'submitted'};
        return route.fulfill({json:{job:{id,scope:'report',sendAttemptCount:1,...job}}});
      }
      return route.abort();
    });
    const p=await ctx.newPage();p.setDefaultTimeout(6000);await p.goto(site);
    const pending=p.locator('.dncp-answer').filter({hasText:'送信済みです'});
    const retry=p.getByRole('button',{name:'未送信の質問をもう一度送る'});
    await pending.waitFor();await retry.waitFor();await p.getByText('対象の記事・質問が見つかりません。').waitFor();
    assert.ok((await pending.getByRole('link',{name:'公式RAGを開く ↗'}).getAttribute('href')).includes('/bot/'));
    assert.match(await retry.locator('..').innerText(),/未送信/);
    reads=[];done=true;
    let release;
    delayRead=new Promise(r=>{release=r;});
    const readStarted=new Promise(r=>{answerRead=r;});
    await pending.getByRole('button',{name:'この回答を更新'}).click();await readStarted;
    assert.ok(await pending.getByRole('button',{name:'確認中…'}).isDisabled());
    const captured=[...reads];assert.deepEqual(captured,[id]);
    release();delayRead=null;
    const links=p.locator('.dncp-report-marker');
    await links.first().waitFor();
    assert.equal(await p.getByRole('link',{name:'公式RAGで会話を開く ↗'}).getAttribute('href'),conversation);
    const target=index=>trusted?'https://ieweb01/api/copilot/jobs/'+id+'/report-sources/'+index:
      conversation+'#:~:text='+encodeURIComponent(refs[index].marker);
    await p.waitForFunction(href=>document.querySelector('.dncp-report-marker')?.href===href,target(1));
    assert.equal(probe,1);
    assert.deepEqual(await links.allTextContents(),['[1]','[2]','[2]']);
    assert.ok((await p.locator('.dncp-answer-text').filter({hasText:'二つの報告'}).innerText()).includes('[99]'));
    for(const [n,index] of [1,0,0].entries()){
      assert.equal(await links.nth(n).getAttribute('href'),target(index));
      assert.equal(await p.locator('.dncp-report-source').nth(index).getAttribute('href'),target(index));
      assert.match(await links.nth(n).getAttribute('aria-label'),new RegExp(refs[index].document));
    }
    await p.locator('.dncp-answer').getByRole('status').filter({hasText:'確認'}).waitFor();
    assert.equal(posts,0);
    await retry.click();
    await p.getByText('送信済みです。技術報告書RAGの回答を待っています。').waitFor();
    assert.equal(posts,1);
    console.log('PASS inline/adjacent citations, '+(trusted?'trusted HTTPS documents':'official RAG fallback')+', isolated status refresh, stale history and explicit unsent retry.');
  }finally{await ctx.close();}
}
(async()=>{
  const browser=await chromium.launch({channel:'msedge',headless:true});
  try{await verify(browser,true);await verify(browser,false);}finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
