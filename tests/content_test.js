const fs=require('fs'),{JSDOM}=require('jsdom'),{execSync}=require('child_process');
process.env.COOP_AGENT_EXAMPLE='1';   // the example profile, never your own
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
  for(const s of plan){ results[s.key]=s.action==='ask'?'ASK':await w.__caTest.apply(s,{id:'t'},'Alex_Example_Resume.pdf'); }
  const R=w.__caTest.REG(); const d=w.document;
  console.log('\nafter fill:');
  for(const f of Object.values(R)){ const el=f.els[0];
    let v= f.type==='radio'||f.type==='checkbox'&&f.options? f.els.filter(e=>e.checked).map(e=>e.value).join(','): f.type==='checkbox'? el.checked : f.type==='select'? el.options[el.selectedIndex]?.text : f.type==='buttons'? '(clicked: '+(f.els.find(b=>b.__clicked)?.textContent||'?')+')' : el.value;
    console.log('  ',(f.label||'').slice(0,58).padEnd(60), String(v).slice(0,40).padEnd(42), results[f.key]); }
  // a react-select (Greenhouse) keeps its pick beside the search box, not in it: it must read back as chosen
  const shirt=Object.values(R).find(f=>f.label==='Team shirt size');
  const snap=w.__caTest.snapshot().elements.find(e=>e.label==='Team shirt size');
  if(!shirt||w.__caTest.valueOf(shirt)!=='Medium'||!w.__caTest.fieldFilled(shirt)||snap?.value!=='Medium'){ console.error('FAIL: react-select pick not read back', shirt&&w.__caTest.valueOf(shirt), snap?.value); process.exit(1); }
  console.log('\nok: react-select pick read back');
  // Workday: an uploaded resume reads back as there, and its success notice is not an error (a real failure still is)
  const wd=w.__caTest.snapshot().elements.find(e=>e.kind==='file'&&/5MB/.test(e.label)); const errs=w.__caTest.errorsOnPage();
  if(!wd||!/Alex_Example_Resume\.pdf/.test(wd.value)||errs.some(t=>/success/i.test(t))||!errs.some(t=>/failed/i.test(t))||!errs.some(t=>/not uploaded/i.test(t))){ console.error('FAIL: Workday upload read back', wd, errs); process.exit(1); }
  console.log('ok: Workday uploaded resume read back, success notice not an error');
  // Ashby's autofill-from-resume puts the school email in "Email": the rules' own email replaces it
  const am=Object.values(R).find(f=>f.els[0].id==='ashmail'), ash=plan.find(s=>s.key===am?.key); am.els[0].value='you@uwaterloo.ca';
  if(!am||!ash||!w.__caTest.sitePreset(am,ash,0)||w.__caTest.sitePreset(am,{...ash,value:'you@uwaterloo.ca'},0)||w.__caTest.sitePreset(am,ash,2)){ console.error('FAIL: Ashby prefilled email not replaced', ash); process.exit(1); }
  console.log('ok: site-prefilled school email is replaced by the rules\' email');
  // "Thank you for your interest" at the end of a job description is no confirmation while the form is there
  if(w.__caTest.confirmed()){ console.error('FAIL: job-description thanks read as a confirmation'); process.exit(1); }
  console.log('ok: a thank-you line beside the form is not a confirmation');
  if(w.__caTest.postingClosed()){ console.error('FAIL: an open form read as a closed posting'); process.exit(1); }
  const gone=new JSDOM('<h1>Job not found</h1><p>The job you requested was not found.</p><a href="/x">View all open positions</a>',{runScripts:'outside-only'});
  gone.window.__caNoLayout=true; gone.window.CSS=w.CSS; gone.window.chrome=w.chrome; gone.window.eval(fs.readFileSync(ROOT+'/extension/content.js','utf8'));
  if(!gone.window.__caTest.postingClosed()){ console.error('FAIL: "Job not found" not read as a closed posting'); process.exit(1); }
  console.log('ok: a taken-down posting is recognised');
  if(w.__caTest.best(['Academy of Art University','Arizona State University'],'University of Waterloo')){ console.error('FAIL: a school picked on "University of"'); process.exit(1); }
  if(w.__caTest.best(['Academy of Art University','University of Waterloo'],'University of Waterloo')!=='University of Waterloo'){ console.error('FAIL: the right school not picked'); process.exit(1); }
  console.log('ok: "University of Waterloo" is never "Academy of Art University"');
  if(!fields.some(f=>f.type==='checkbox'&&f.label==='Are you open to relocating to Los Angeles?')){ console.error('FAIL: a tick-box group read as its first option', fields.filter(f=>f.type==='checkbox').map(f=>f.label)); process.exit(1); }
  console.log('ok: a tick-box group is labelled by its question, not "Yes"');
  const sb=w.__caTest.submitButton(); if(!sb||sb.id==='topapply'){ console.error('FAIL: the page-top "Apply" taken for Submit', sb&&sb.outerHTML); process.exit(1); }
  console.log('ok: Submit is the form\'s own button, not the "Apply" at the top');
})();
