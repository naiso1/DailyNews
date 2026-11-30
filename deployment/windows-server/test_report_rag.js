'use strict';
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {buildQuestion} = require('./copilot-context');
const {createService} = require('./copilot-service');
const {documentUrl} = require('./report-sso.cjs');

async function main() {
  const row = {id:'jp1', title:'見出し', desc:'掲載済み要約'};
  const input = {scope:'report-article', itemId:row.id, question:'どう評価したか'};
  const catalog = {rows:[row]};
  const prompt = buildQuestion(input,catalog,'interior').prompt;
  for (const value of [row.title,row.desc,input.question,'簡潔','出典']) assert.ok(prompt.includes(value));
  assert.doesNotMatch(prompt,/150字/);
  assert.throws(()=>buildQuestion(input,catalog,'exterior'),{safeCode:'NOT_FOUND'});
  assert.throws(()=>buildQuestion({...input,desc:'書き換え'},catalog,'interior'),{safeCode:'INVALID_REQUEST'});
  assert.throws(()=>buildQuestion(input,{rows:[]},'interior'),{safeCode:'NOT_FOUND'});
  assert.ok(!buildQuestion({scope:'report',question:'評価方法は？'},catalog,'interior').prompt.includes(row.desc));
  const ref={document:'report.pdf',page:4};
  const link='https://s3.amazonaws.com/prod-tgrag-app-document-bucket/ie-dev/iid-consultant/内装開発技術報告書/report.pdf?X-Amz-Signature=test';
  assert.equal(new URL(documentUrl(link,ref)).hash,'#page=4');
  for(const bad of [link.replace('amazonaws.com','example.org'),link.replace('report.pdf','other.pdf'),link.replace('内装開発技術報告書','other'),link.split('?')[0]]) assert.equal(documentUrl(bad,ref),null);
  assert.equal(new URL(documentUrl(link.replace('.pdf','.xlsx'),{document:'report.xlsx',page:null})).hash,'');

  const root=fs.mkdtempSync(path.join(os.tmpdir(),'dn-report-test-'));
  const user={email:'owner@example.invalid'},other={email:'other@example.invalid'},id='1'.repeat(64);
  const dir=path.join(root,'accounts',crypto.createHash('sha256').update(user.email).digest('hex'));
  fs.mkdirSync(path.join(dir,'jobs'),{recursive:true});
  const write=(file,value)=>fs.writeFileSync(path.join(dir,file),JSON.stringify(value));
  const service=createService({root,edition:'interior'});
  try{
    write('account.json',{revision:'a',connected:true});
    write('jobs/'+id+'.json',{id,scope:'report',edition:'interior',revision:'a',status:'done',sendAttemptCount:1,answer:'回答',reportPrompt:'private input'});
    assert.equal(service.getJob(user,id).answer,'回答');
    assert.equal(service.getJob(user,id).reportPrompt,undefined);
    assert.throws(()=>service.getJob(other,id),{safeCode:'NOT_FOUND'});
    await assert.rejects(service.reportSource(other,id,0),{safeCode:'NOT_FOUND'});
    assert.throws(()=>createService({root,edition:'exterior'}).getJob(user,id),{safeCode:'NOT_FOUND'});
    assert.throws(()=>service.retry(user,id,'any'),{safeCode:'INVALID_REQUEST'});
    write('account.json',{revision:'b',connected:true});
    assert.throws(()=>service.getJob(user,id),{safeCode:'NOT_FOUND'});
  }finally{await service.close();fs.rmSync(root,{recursive:true,force:true});}
  console.log('PASS: report prompts, citation binding, edition and member isolation, revocation and retry protection');
}
main().catch(e=>{console.error(e);process.exitCode=1;});
