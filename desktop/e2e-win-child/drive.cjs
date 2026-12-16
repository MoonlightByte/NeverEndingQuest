// Run only through run.ps1 on the disposable Windows job. CDP attaches to the
// installed shell without injecting a preload or replacing its server.
const { root, install, out, mask, processes, collect } = require('./collect.cjs')
const { seed, name } = require('./seed.cjs')
const { chromium } = require('playwright')
const { spawn } = require('node:child_process')
const { once } = require('node:events')
const { setTimeout: delay } = require('node:timers/promises')
const fs = require('node:fs')
const net = require('node:net')
const path = require('node:path')
const assert = require('node:assert/strict')
const phase = process.argv[2]
assert(['responses','electron'].includes(phase))
assert.equal(process.env.CHECK_RUNNER,'github-hosted')
assert.equal(process.env.DESKTOP_TEST_BLOCKED,'yes')
const logFile = path.join(root,'logs','desktop.log')
const desktop = () => fs.existsSync(logFile) ? fs.readFileSync(logFile,'utf8') : ''
const read = file => JSON.parse(fs.readFileSync(file,'utf8'))
let app, browser, page, baseline, origin
function log(text) {
  const line = new Date().toISOString()+' '+mask(text)
  fs.appendFileSync(path.join(out,'driver.log'), line+'\n')
  console.log(line)
}
async function until(label, fn, timeout=90000, interval=200) {
  const end = Date.now()+timeout
  let last
  while (Date.now()<end) {
    try { const value = await fn(); if (value) return value } catch (e) { last=e }
    await delay(interval)
  }
  throw new Error(label+' timed out. '+(last?.message ?? ''))
}
async function shot(label, target=page) {
  await target.screenshot({path:path.join(out,label+'.png'),timeout:10000,
    mask:[target.locator('input[type=password]')]})
  log('Captured '+label)
}
const ready = () => desktop().slice(baseline)
const game = () => browser.contexts().flatMap(c=>c.pages()).find(p=>/^http:\/\/127\.0\.0\.1:\d+\/play\//.test(p.url()))
async function launch(label) {
  assert.deepEqual(processes(label+' prelaunch'),[])
  const portFinder=net.createServer()
  portFinder.listen(0,'127.0.0.1')
  await once(portFinder,'listening')
  const port=portFinder.address().port
  await new Promise(resolve=>portFinder.close(resolve))
  baseline=desktop().length
  const env=cleanEnv()
  app=spawn(path.join(install,'NeverEndingQuest.exe'),
    ['--remote-debugging-address=127.0.0.1','--remote-debugging-port='+port,'--disable-gpu'],
    {env,cwd:install,stdio:['ignore','pipe','pipe']})
  app.on('error',e=>log('Launch failed '+e.message))
  app.on('exit',code=>log('Shell exit '+code))
  for (const stream of [app.stdout,app.stderr]) stream.resume()
  log(label+' shell pid='+app.pid)
  const endpoint='http://127.0.0.1:'+port
  await until('Electron CDP',async()=> (await fetch(endpoint+'/json/version',{signal:AbortSignal.timeout(1500)})).ok,45000)
  browser=await chromium.connectOverCDP(endpoint,{timeout:20000,noDefaults:true})
  page=await until('packaged /play/ window',game,150000)
  page.setDefaultTimeout(45000)
  page.on('pageerror',e=>log('Page exception '+e.message))
  await page.bringToFront()
  await page.setViewportSize({width:1400,height:900})
  await page.waitForFunction(()=>!!window.neqDesktop)
  const current=new URL(page.url()).origin
  if(origin && origin!==current) log('Cold relaunch chose a different port')
  origin=current
  assert.match(ready(),/desktop \S+ start packaged=true/)
  assert.match(ready(),/server ready port=/)
  const rows=processes(label+' running')
  assert(rows.some(r=>r.Name==='run_web.exe' && r.ParentProcessId===app.pid),'Missing packaged child')
  log(label+' ready at '+origin)
}
// Send WM_CLOSE through the real game window. Warm PowerShell before the
// switch so process startup latency cannot turn this into a post-ready quit.
async function armClose() {
  const ps=spawn('powershell.exe',['-NoProfile','-NonInteractive','-Command',
    `$ErrorActionPreference='Stop'; $game=Get-Process -Id ${app.pid};
     if (!$game.MainWindowHandle) {throw 'No visible desktop window'};
     [Console]::WriteLine('armed');
     if ([Console]::ReadLine() -ne 'close') {exit 2};
     if (!$game.CloseMainWindow()) {exit 3}; exit 0`],
    {stdio:['pipe','pipe','pipe'],windowsHide:true})
  let answer=''
  ps.stdout.on('data',chunk=>{answer+=chunk})
  ps.stderr.on('data',chunk=>log(String(chunk)))
  await until('native window close arm',()=>answer.includes('armed'),15000)
  return async()=>{
    ps.stdin.end('close\r\n')
    await until('native close request',()=>ps.exitCode!==null,10000)
    assert.equal(ps.exitCode,0)
  }
}
async function stopped(label,offset) {
  await until('Electron exit',()=>app.exitCode!==null,120000)
  assert.equal(app.exitCode,0)
  await until('no installed processes',()=>processes(label+' after quit').length===0,30000,750)
  const tail=desktop().slice(offset)
  assert.match(tail,/server exited code=0\b/)
  assert.doesNotMatch(tail,/force quit requested/)
  log(label+' normal shutdown, no survivors')
  collect(label)
}
async function quit(label) {
  const close=await armClose()
  const offset=desktop().length
  await close()
  await stopped(label,offset)
}
function cleanEnv() {
  const env={}
  for (const k of ['PATH','SystemRoot','SystemDrive','WINDIR','ComSpec','PATHEXT','TEMP','TMP',
    'APPDATA','LOCALAPPDATA','USERPROFILE','USERNAME','PROCESSOR_ARCHITECTURE','NUMBER_OF_PROCESSORS',
    'ProgramData','ProgramFiles','HOMEDRIVE','HOMEPATH']) if(process.env[k]) env[k]=process.env[k]
  return env
}

const {execFileSync} = require('node:child_process')
const {fixture} = require('./fixture.cjs')
const responses = phase==='responses'
const marker = 'Silver lantern '+require('node:crypto').randomBytes(8).toString('hex')
const delivery = fs.readFileSync('prompts/narration_delivery.txt','utf8').replace(/\r/g,'').trim()
const serverExe = path.join(install,'resources','server','run_web.exe')
let serverPid, fault, count=0, stories=0
// Resolve the CLIENT half of this established TCP connection while the
// provider is waiting. Never record command lines or request headers.
function childOwner(client,listener) {
  const table=execFileSync('netstat.exe',['-ano','-p','tcp'],{encoding:'utf8',timeout:5000})
  const rows=table.split(/\r?\n/).map(l=>l.trim().split(/\s+/))
    .filter(a=>a[1]==='127.0.0.1:'+client && a[2]==='127.0.0.1:'+listener && a[3]==='ESTABLISHED')
  assert.equal(rows.length,1,'Expected one connected client')
  const pid=Number(rows[0][4])
  assert(Number.isInteger(pid) && pid>0)
  const ps="$p=Get-CimInstance Win32_Process -Filter 'ProcessId="+pid+"'; "+
    "if (!$p) {exit 2}; [pscustomobject]@{parent=$p.ParentProcessId; image=($p.ExecutablePath -eq $env:EXPECTED_SERVER); "+
    "provider=($p.CommandLine -match '--provider-child')} | ConvertTo-Json -Compress"
  const who=JSON.parse(execFileSync('powershell.exe',['-NoProfile','-NonInteractive','-Command',ps],
    {encoding:'utf8',timeout:7000,env:{...cleanEnv(),EXPECTED_SERVER:serverExe}}))
  log(phase+' client pid='+pid+' '+JSON.stringify(who))
  assert.equal(who.parent,serverPid)
  assert(who.image && who.provider,'Sender was not the installed provider child')
}
const endpoint = require('node:http').createServer(async(req,res)=>{
  try {
    const n=++count
    assert(n<=12,'Unexpected retry loop')
    assert.equal(req.method,'POST')
    const chunks=[]
    for await(const chunk of req) chunks.push(chunk)
    const body=JSON.parse(Buffer.concat(chunks))
    const site=req.headers['x-neq-call-site']
    const {story,stream}=fixture(responses,req.url,site,body,delivery,marker)
    log(phase+' request '+n+' '+req.url+' story='+story)
    if(story) {
      childOwner(req.socket.remotePort,req.socket.localPort)
      ++stories
    }
    res.writeHead(200,{'Content-Type':'text/event-stream','Connection':'close'})
    res.end(stream)
  } catch(e) {
    fault=e
    log(phase+' endpoint failure '+e.stack)
    res.writeHead(400).end()
  }
})
async function gateway(base) {
  // The installed server accepts the gateway flag directly. The Electron
  // shell does not forward it. Use its packaged React UI in runner Edge.
  app=spawn(serverExe,['--no-browser','--port','0','--data-dir',root,'--provider-gateway',base],
    {cwd:root,env:{...cleanEnv(),NEQ_DESKTOP:'1',PYTHONUNBUFFERED:'1'},stdio:['ignore','pipe','pipe']})
  serverPid=app.pid
  const lines=require('node:readline')
  for(const input of [app.stdout,app.stderr]) {
    lines.createInterface({input}).on('line',line=>fs.appendFileSync(path.join(out,'responses-server.log'),mask(line)+'\n'))
  }
  app.on('exit',code=>log('Gateway server exit '+code))
  origin=await until('frozen server health',async()=>{
    const p=read(path.join(root,'run','port'))
    assert.equal(p.pid,serverPid)
    const url='http://127.0.0.1:'+p.port
    const res=await fetch(url+'/play/',{signal:AbortSignal.timeout(2500)})
    await res.text()
    return res.ok && url
  },120000)
  browser=await chromium.launch({channel:'msedge',headless:true})
  page=await browser.newPage({viewport:{width:1400,height:900}})
  await page.goto(origin+'/play/',{waitUntil:'domcontentloaded'})
}
async function run() {
  seed()
  endpoint.listen(0,'127.0.0.1')
  await once(endpoint,'listening')
  const base='http://127.0.0.1:'+endpoint.address().port+'/v1'
  const key='sk-test-'+'0'.repeat(48)
  const settings=responses?{model_provider:'openai',openai_api_key:key}:
    {model_provider:'lmstudio',local_base_url:base,local_model:'fixture-local',local_api_key:key}
  fs.writeFileSync(path.join(root,'user_settings.json'),JSON.stringify(settings),{flag:'wx'})
  if(responses) await gateway(base)
  else {
    await launch(phase)
    serverPid=read(path.join(root,'run','port')).pid
    assert(processes('Electron server').some(p=>p.ProcessId===serverPid && p.ParentProcessId===app.pid))
  }
  log(phase+' server pid='+serverPid)
  page.setDefaultTimeout(45000)
  await page.locator('.neq-character-name:visible, .tcs-name h3:visible').filter({hasText:name}).first().waitFor()
  await shot(phase+'-ready')
  await page.getByRole('button',{name:/^(New Game|Start Game)$/i}).first().click()
  const reply=page.locator('[data-message-type="narration"]:visible').filter({hasText:marker}).first()
  await reply.waitFor({state:'visible',timeout:105000})
  await reply.scrollIntoViewIfNeeded()
  await shot(phase+'-reply')
  assert.equal(await page.locator('[data-message-type="error"]:visible').count(),0,'Visible error card')
  if(fault) throw fault
  assert(stories>=1,'No T067 from frozen child')
  log(phase+' visible reply '+marker)
  if(!responses) await quit(phase)
}
async function main() {
  try {
    await run()
  } catch(e) {
    log(phase+' failed '+e.stack)
    if(page && !page.isClosed()) await shot(phase+'-failure').catch(()=>{})
    process.exitCode=1
  } finally {
    log(phase+' requests='+count+' confirmed storyteller='+stories)
    if(app?.pid && app.exitCode===null) {
      try { execFileSync('taskkill.exe',['/PID',String(app.pid),'/T','/F'],{timeout:15000}) }
      catch {log('Cleanup failed for '+app.pid);process.exitCode=1}
    }
    if(browser) await browser.close().catch(()=>{})
    endpoint.close()
    collect(phase)
    if(!process.exitCode) log(phase+' PASS')
  }
}
main().catch(e=>{log(e.stack);process.exitCode=1})
