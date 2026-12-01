// The API authorization header arrives on a private stdin pipe and is never logged.
const fs = require('node:fs/promises');
const path = require('node:path');
const z = require('node:zlib');
const { setTimeout: sleep } = require('node:timers/promises');
const root = path.join(__dirname, 'icu');
async function main() {
  let input = '';
  for await (const part of process.stdin) input += part;
  const headers = {Authorization: input.trim()};
  const activities = JSON.parse(await fs.readFile(path.join(root,'activities.json'),'utf8'));
  const jobs = [];
  const types = {detail:'?intervals=true',streams:'/streams.json',original:'/file'};
  const tick = {total:0, cached:0, saved:0, unavailable:0, failed:0, state:'running'};
  for (const k of Object.keys(types)) await fs.mkdir(path.join(root,k),{recursive:true});
  for (const a of activities) {
    if (!/^\w[-\w]*$/.test(a.id)) throw Error('Unexpected activity ID');
    for (const [k,suffix] of Object.entries(types)) jobs.push({k,id:a.id,suffix});
  }
  tick.total = jobs.length;
  let next = 0, launch = Date.now(), backoff = 0, lastReport = 0;
  function stamp() {return new Date().toISOString();}
  async function atomic(file, data) {
    await fs.writeFile(file+'.part',data);
    await fs.rename(file+'.part',file);
  }
  async function check(file) {
    try {await fs.access(file); return true;} catch {return false;}
  }
  async function saveProgress() {
    await fs.writeFile(path.join(root,'progress.json'),JSON.stringify({...tick,time:stamp()}));
  }
  async function job({k,id,suffix}) {
    const file = path.join(root,k,id+(k==='original'?'.bin':'.json.gz'));
    const err = file+'.status.json';
    if (await check(file)) {tick.cached++; return;}
    if (await check(err)) {
      const prior = JSON.parse(await fs.readFile(err,'utf8'));
      if ([404,204,422].includes(prior.status)) {tick.unavailable++; return;}
    }
    for (let i=0; i<4 && tick.state==='running';i++) {
      const when = Math.max(Date.now(), launch, backoff);
      launch=when+185;
      await sleep(Math.max(0,when-Date.now()));
      if (tick.state!=='running') return;
      if (Date.now()<backoff) await sleep(backoff-Date.now());
      let response, status='connection';
      try {
        response=await fetch('https://intervals.icu/api/v1/activity/'+id+suffix,
          {headers, signal:AbortSignal.timeout(90000),redirect:'error'});
        status=response.status;
        if (status===200) {
          const body=Buffer.from(await response.arrayBuffer());
          if (k!=='original') JSON.parse(body.toString('utf8'));
          await atomic(file,k==='original'?body:z.gzipSync(body,{level:2}));
          if (await check(err)) await fs.unlink(err);
          tick.saved++;return;
        }
        await response.body?.cancel();
      } catch {}
      if (status===429) {
        const retry=response?.headers.get('Retry-After');
        const seconds=retry ? (Number.isFinite(Number(retry))? Number(retry): (Date.parse(retry)-Date.now())/1000) : 60;
        backoff=Math.max(backoff,Date.now()+Math.max(1,seconds||60)*1000);
      }
      if (([429,500,502,503,504,'connection'].includes(status)) && i<3) {
        await sleep(Math.max(backoff-Date.now(), 2000*(i+1)));continue;
      }
      await atomic(err,JSON.stringify({status,time:stamp()}));
      if ([401,429].includes(status)) tick.state='paused-http-'+status;
      if ([403,404,204,422].includes(status)) tick.unavailable++;else tick.failed++;
      return;
    }
  }
  await saveProgress();
  async function worker() {
    while (next<jobs.length && tick.state==='running') {
      const todo=jobs[next++];
      await job(todo);
      if (Date.now()-lastReport>4000) {lastReport=Date.now(); await saveProgress();}
    }
  }
  await Promise.all(Array.from({length:5},worker));
  if (tick.state==='running') tick.state='finished';
  await saveProgress();
}
main().catch(async e=>{
  await fs.writeFile(path.join(root,'worker-error.json'),JSON.stringify({error:e.name,code:e.code||null}));
  process.exitCode=1;
});
