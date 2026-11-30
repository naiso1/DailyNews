'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const ui=require('../../dailynews_copilot_companion.js');
test('normal URLs load the companion once, classic remains available, and loading never sends a question',()=>{
 const vm=require('node:vm'),fs=require('node:fs');
 const script=fs.readFileSync(require.resolve('../../dailynews_copilot.js'),'utf8');
 for(const basePath of ['', '/exterior'])for(const search of ['', '?new=1', '?copilot=companion', '?copilot=classic']){
  const appended=[];let requests=0;
  const window={DAILYNEWS_CONFIG:{basePath},addEventListener(){}};
  const context={window,location:{search,hash:'',protocol:'http:'},URLSearchParams,Map,
   document:{createElement:tag=>({tag}),head:{append:node=>appended.push(node)}},fetch:()=>{requests++;throw new Error('Unexpected request on load');}};
  vm.runInNewContext(script,context);
  assert.equal(requests,0);
  assert.deepEqual(appended.map(n=>n.src||n.href),search.includes('classic')?[]:[basePath+'/dailynews_copilot_companion.css',basePath+'/dailynews_copilot_companion.js']);
 }
});
test('follow-up includes only an explicitly completed answer within server limit',()=>{
 assert.equal(ui.composeQuestion(' 質問 '),'質問');
 assert.throws(()=>ui.composeQuestion('x',{status:'needs_review',question:'prior',answer:'unknown'}),/NO_PRIOR_ANSWER/);
 const result=ui.composeQuestion('比較して',{status:'done',question:'前の質問',answer:'参考回答'});
 assert.match(result,/前の回答（参考）：参考回答/);assert.match(result,/追加の質問：比較して/);
 assert.throws(()=>ui.composeQuestion('x'.repeat(1001)),/INVALID_REQUEST/);
 assert.throws(()=>ui.composeQuestion('x'.repeat(800),{status:'done',question:'q',answer:'a'.repeat(400)}),/FOLLOWUP_TOO_LONG/);
});
test('lost response blocks repeating identical scope/article/question',()=>{
 const input={scope:'article',itemId:'jp1',question:'q'};
 assert.equal(ui.canRepeat([{uncertain:true,input}],input),false);
 assert.equal(ui.canRepeat([{uncertain:true,input}],{...input,itemId:'jp2'}),true);
 assert.equal(ui.canRepeat([{uncertain:false,input}],input),true);
});
test('private state uses member identity and rejects unsafe/provider-impostor URLs',()=>{
 assert.notEqual(ui.identity({id:1,email:'a@example.com'}),ui.identity({id:2,email:'b@example.com'}));
 assert.equal(ui.httpUrl('javascript:alert(1)'),null);
 assert.equal(ui.httpUrl('https://copilot.microsoft.com.evil.test/',true),null);
 assert.equal(ui.httpUrl('http://copilot.microsoft.com/',true),null);
 assert.equal(ui.httpUrl('https://copilot.cloud.microsoft/chat/',true),'https://copilot.cloud.microsoft/chat/');
});
test('HTTP report citations point to the official conversation and its recorded marker; HTTPS retains direct documents',()=>{
 const conversation='https://tg-knowledge-hub.toyoda-gosei.cloud/'+'0'.repeat(26);
 const job={id:'a'.repeat(64),reportConversation:conversation,reportRefs:[{marker:'[2]'},{marker:'[7]'}]};
 const source=(origin,index=0)=>ui.reportSourceUrl(origin,'/api',job,index);
 assert.equal(source('http://ieweb01'),conversation+'#:~:text=%5B2%5D');
 assert.equal(source('http://ieweb01:8082',1),conversation+'#:~:text=%5B7%5D');
 assert.equal(source('https://ieweb01',1),'https://ieweb01/api/copilot/jobs/'+job.id+'/report-sources/1');
 assert.equal(source('http://ieweb01',2),null);
 delete job.reportRefs[0].marker;
 assert.equal(source('http://ieweb01'),conversation);
 for(const invalid of [conversation.replace('.cloud/','.cloud.example/'),conversation+'?access=test',undefined]){
   job.reportConversation=invalid;
   assert.equal(source('http://ieweb01'),null);
 }
 assert.equal(ui.reportSourceUrl('https://ieweb01','https://other.invalid/api',job,0),null);
});
