#!/usr/bin/env node
const fs=require('node:fs');const assert=require('node:assert/strict');
const crypto=require('node:crypto');
const SHA=s=>crypto.createHash('sha256').update(s).digest('hex').toUpperCase();
const MARK=/^const DATA=(\[[^\r\n]*\]);\r?$/m;
const META='data-burs-sync-v1';
const ISO=s=>typeof s==='string'&&/^2027-\d\d-\d\d$/.test(s)&&!Number.isNaN(Date.parse(s))&&new Date(s).toISOString().slice(0,10)===s;
const safe=s=>{try{const u=new URL(s);return u.protocol==='https:'&&!u.username&&!u.password}catch{return false}};
const dates=r=>r.examDates?String(r.examDates).split(',').map(s=>s.trim()).filter(ISO).sort():(r.days||[]).map(s=>'2027-01-'+String(s).padStart(2,'0')).filter(ISO).sort();
const contentJson=x=>JSON.stringify(x).replace(/</g,'\\u003c').replace(/\u2028/g,'\\u2028').replace(/\u2029/g,'\\u2029');
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function update(src,feed){
 assert(src.includes('izmir-bursluluk-2027-public-v1')&&src.includes('id="viewSchools"')&&src.includes('id="openMap"'),'Yanlış panel');
 assert(MARK.test(src)&&src.split('const DATA=').length===2,'Tek okul veri bloğu bulunmalı');
 assert(feed.schema===1&&Array.isArray(feed.records)&&feed.records.length<=400&&Number.isSafeInteger(feed.run)&&feed.run>0,'Geçersiz paket');
 assert(Number.isFinite(Date.parse(feed.checked_at))&&Number.isSafeInteger(feed.sources_ok)&&Number.isSafeInteger(feed.sources_total)&&feed.sources_ok>=0&&feed.sources_total>=feed.sources_ok,'Geçersiz çalışma kaydı');
 if (Date.parse(feed.checked_at) > Date.now() + 120000 || Date.now() - Date.parse(feed.checked_at) > 6*3600000) throw new Error('Stale verification feed');
 assert(feed.records.length > 0 && feed.sources_ok >= Math.ceil(feed.sources_total / 2), 'Insufficient official checks; last live snapshot kept');
 const rows=JSON.parse(src.match(MARK)[1]);assert(rows.length>=19&&new Set(rows.map(x=>x.id)).size===rows.length,'Beklenmeyen tablo');
 const have=new Map(rows.map(v=>[v.id,v]));
 let ids=new Set();let changes=[];let ignored=[];
 for(const item of feed.records){
  assert(/^[a-z0-9-]+$/.test(item.id)&&!ids.has(item.id)&&safe(item.source),'Güvensiz veya yinelenen kaynak');ids.add(item.id);
  assert(Number.isFinite(Date.parse(item.verified_at))&&Date.parse(item.verified_at)<=Date.parse(feed.checked_at),'Teyit zamanı geçersiz');
  if(Date.parse(feed.checked_at)-Date.parse(item.verified_at)>172800000){ignored.push(item.id+': eski kaynak');continue;}
  const r=have.get(item.id);
  if (r?.syncAt && Date.parse(r.syncAt) > Date.parse(item.verified_at)) { ignored.push(item.id+': önceki teyit daha yeni'); continue; }
  if(!r||r.watch){ignored.push(item.id+': kampüs panelde teyitte');continue;}
  const ds=item.examDates;
  assert(Array.isArray(ds)&&ds.length>0&&ds.length<=7&&ds.every(ISO)&&new Set(ds).size===ds.length,'Geçersiz sınav tarihi');
  if(item.deadline)assert(ISO(item.deadline)&&item.deadline<=[...ds].sort().at(-1),'Geçersiz son başvuru');
  const old=dates(r), now=[...ds].sort();let touched=[];
  if(old.join()!==now.join()){
   r.examDates=now.join(', ');r.days=[];
   r.sessions='Tarih güncellendi; oturum saatini okuldan teyit edin.';
   touched.push('tarih');
  }
  if(item.deadline&&r.deadline!==item.deadline){r.deadline=item.deadline;touched.push('son başvuru');}
  if(touched.length){r.syncEvidence=item.source;r.syncAt=item.verified_at;changes.push({id:r.id,fields:touched,source:item.source});}
 }
 const start='<p '+META+'="true"';
 const stamp=new Intl.DateTimeFormat('tr-TR',{dateStyle:'medium',timeStyle:'short',timeZone:'Europe/Istanbul'}).format(new Date(feed.checked_at));
 const message='Otomatik kaynak kontrolü: '+stamp+' · '+feed.sources_ok+'/'+feed.sources_total+' kaynak erişilebilir'+(feed.sources_ok===0?' · Önceki veriler korundu':'')+'.';
 const badge=start+' class="sub" style="font-size:.93rem;margin-top:4px">'+esc(message)+'</p>';
 let out=src.replace(MARK,()=> 'const DATA='+contentJson(rows)+';');
 const badgeRE=/<p data-burs-sync-v1="true"[^>]*>[^<]*<\/p>/;
 if(badgeRE.test(out))out=out.replace(badgeRE,()=>badge);
 else{assert(out.split('</header>').length===2,'Panel başlığı bulunamadı');out=out.replace('</header>',()=>badge+'\n</header>');}
 // Existing user-owned dates may overlay a refreshed source record. A stale chosen day must appear as needing re-selection.
 out=out.replace('missing=plans.filter(s=>!s.planned||s.planned<now)','missing=plans.filter(s=>!s.planned||s.planned<now||!dates(s).includes(s.planned))');
 return {out,changes,ignored,count:rows.length};
}
if (require.main === module) {
 const feedPath=process.argv[2];
 assert(feedPath, 'Verification feed path required');
 const panel='index.html';
 assert(!fs.lstatSync(panel).isSymbolicLink(), 'Unexpected panel target');
 const html=fs.readFileSync(panel,'utf8');
 const feed=JSON.parse(fs.readFileSync(feedPath,'utf8'));
 const {out,changes,count}=update(html,feed);
 assert(count>=62 && out.includes('İzmir bursluluk paneli') && !/Can’ın bursluluk paneli|Ahmet|Yoldaş|file:\/\//.test(out), 'Invalid public snapshot');
 const temp='index.html.tmp-'+process.pid;
 try {
  fs.writeFileSync(temp,out,{flag:'wx'});
  assert.equal(SHA(fs.readFileSync(panel,'utf8')),SHA(html),'The panel changed while applying data');
  fs.renameSync(temp,panel);
 } finally { if(fs.existsSync(temp))fs.unlinkSync(temp); }
 console.log(JSON.stringify({records:count,changed:changes.length,sources_ok:feed.sources_ok,sources_total:feed.sources_total,checked_at:feed.checked_at}));
}
module.exports={update,dates};
