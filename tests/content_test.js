const fs=require('fs'),{JSDOM}=require('jsdom'),{execSync}=require('child_process');
const ROOT=require('path').resolve(__dirname,'..');const TMP=require('os').tmpdir()+'/ca_fields.json';
const dom=new JSDOM(fs.readFileSync(ROOT+'/tests/fixtures.html','utf8'),{runScripts:'outside-only',pretendToBeVisual:true});
const w=dom.window; w.__caNoLayout=true; w.CSS={escape:s=>s.replace(/([^\w-])/g,'\\$1')};
w.chrome={runtime:{sendMessage:(m,cb)=>cb({}),onMessage:{addListener(){}}}};
w.HTMLButtonElement.prototype.click=(function(o){return function(){this.__clicked=true;return o.call(this)}})(w.HTMLButtonElement.prototype.click);
w.eval(fs.readFileSync(ROOT+'/extension/content.js','utf8'));
(async()=>{
  const fields=await w.__caTest.collect();
  console.log('collected',fields.length,'fields'); fields.forEach(f=>console.log('  ',f.key,f.type,f.required?'*':' ',JSON.stringify(f.label).slice(0,70),f.options?JSON.stringify(f.options).slice(0,60):''));
  fs.writeFileSync(TMP,JSON.stringify(fields));
  const plan=JSON.parse(execSync(`cd ${ROOT} && ${fs.existsSync(ROOT+'/.venv/bin/python')?ROOT+'/.venv/bin/python':'python3'} -c "import json;from agent import db, llm;llm.available=lambda: False;db.bank_get=lambda l: None;db.job_answer_get=lambda j, l: None;from agent import learn;learn.get=lambda j, l: None;from agent.answers import build_plan;print(json.dumps(build_plan(json.load(open('${TMP}')),{'id':'t','title':'SWE Intern','company':'Acme','locations':['New York, NY']})))"`).toString());
  const results={};
  for(const s of plan){ results[s.key]=s.action==='ask'?'ASK':await w.__caTest.apply(s,{id:'t'},'Ali_Abzakh_Resume.pdf'); }
  const R=w.__caTest.REG(); const d=w.document;
  console.log('\nafter fill:');
  for(const f of Object.values(R)){ const el=f.els[0];
    let v= f.type==='radio'||f.type==='checkbox'&&f.options? f.els.filter(e=>e.checked).map(e=>e.value).join(','): f.type==='checkbox'? el.checked : f.type==='select'? el.options[el.selectedIndex]?.text : f.type==='buttons'? '(clicked: '+(f.els.find(b=>b.__clicked)?.textContent||'?')+')' : el.value;
    console.log('  ',(f.label||'').slice(0,58).padEnd(60), String(v).slice(0,40).padEnd(42), results[f.key]); }
})();
