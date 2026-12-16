const assert=require('node:assert/strict')
const {spawn,execFile}=require('node:child_process')
const {promisify}=require('node:util')
const {createInterface}=require('node:readline')
const {join}=require('node:path')
const run=promisify(execFile)

function clientPid(table,client,listener) {
  const rows=table.split(/\r?\n/).map(l=>l.trim().split(/\s+/))
    .filter(a=>a[1]==='127.0.0.1:'+client && a[2]==='127.0.0.1:'+listener && a[3]==='ESTABLISHED')
  assert.equal(rows.length,1,'Expected one connected client')
  const pid=Number(rows[0][4])
  assert(Number.isInteger(pid) && pid>0)
  return pid
}
function verify(who,pid,server) {
  assert.equal(who.client,pid)
  assert.equal(who.parent,server)
  assert.equal(who.image,true)
  assert.equal(who.provider,true)
}
function observer(log) {
  const worker=spawn('powershell.exe',['-NoProfile','-NonInteractive','-File',join(__dirname,'owner.ps1')],
    {windowsHide:true,stdio:['pipe','pipe','pipe']})
  const lines=createInterface({input:worker.stdout})[Symbol.asyncIterator]()
  worker.stderr.on('data',chunk=>log('Observer stderr '+String(chunk)))
  worker.on('error',err=>log('Observer error '+err.message))
  worker.stdin.on('error',err=>log('Observer pipe '+err.message))
  async function next(ms) {
    let timer
    try {
      const item=await Promise.race([lines.next(),new Promise((_,reject)=>{
        timer=setTimeout(()=>reject(new Error('Observer timed out')),ms)
      })])
      assert(!item.done,'Observer exited early')
      return item.value
    } finally {clearTimeout(timer)}
  }
  return {
    async ready(){assert.equal(await next(30000),'ready')},
    async sample(client,listener,server,n) {
      const {stdout}=await run('netstat.exe',['-ano','-p','tcp'],{windowsHide:true,timeout:5000})
      const pid=clientPid(stdout,client,listener)
      log('Request '+n+' client port='+client+' pid='+pid)
      worker.stdin.write(pid+'\r\n')
      const who=JSON.parse(await next(10000))
      log('Request '+n+' observer '+JSON.stringify(who))
      verify(who,pid,server)
    },
    close(){worker.stdin.end();worker.kill()}
  }
}
module.exports={observer,verify,clientPid}
