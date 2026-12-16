// Only the disposable runner may inspect its synthetic install. Never collect settings.
const fs = require('node:fs')
const path = require('node:path')
const { execFileSync } = require('node:child_process')
const assert = require('node:assert/strict')
const env = process.env
assert(process.platform === 'win32' && env.GITHUB_ACTIONS === 'true' &&
  env.GITHUB_REF === 'refs/heads/test/win-child')
const install = path.join(env.LOCALAPPDATA, 'Programs', 'NeverEndingQuest')
const root = process.argv[2] === 'responses' ? path.join(env.RUNNER_TEMP, 'gateway-game') : path.join(env.APPDATA, 'NeverEndingQuest')
const out = path.join(env.RUNNER_TEMP, 'evidence')
fs.mkdirSync(out, { recursive: true })
function mask(value) {
  return String(value).split(/\r?\n/).map(line =>
    /token|api.?key|password|secret|authorization|bearer|env-keys|sk-|cookie|credential|[a-z0-9_+/=-]{42,}/i.test(line)
      ? '[sensitive line omitted]' : line).join('\n')
}
function processes(stage) {
  const cmd = `$ErrorActionPreference='Stop'
    $base = Join-Path $env:LOCALAPPDATA 'Programs\\NeverEndingQuest\\'
    $rows = @(Get-CimInstance Win32_Process | Where-Object {
      ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($base, 'OrdinalIgnoreCase')) -or
      $_.Name -in @('NeverEndingQuest.exe','run_web.exe','firelight-apply.exe','nql-apply.exe')
    } | Select-Object Name,ProcessId,ParentProcessId)
    ConvertTo-Json -Compress -InputObject $rows`
  const rows = JSON.parse(execFileSync('powershell.exe', ['-NoProfile','-NonInteractive','-Command',cmd],
    { encoding: 'utf8', timeout: 15000 }))
  fs.appendFileSync(path.join(out,'processes.txt'), new Date().toISOString()+' '+stage+' '+JSON.stringify(rows)+'\n')
  return rows
}
function collect(stage) {
  for (const file of ['logs/desktop.log','logs/server.log','logs/desktop.log.1','logs/server.log.1','.hero-games/registry.json']) {
    const source = path.join(root,file)
    if (!fs.existsSync(source)) continue
    const raw = fs.readFileSync(source,'utf8')
    const data = file.endsWith('json') ? JSON.stringify(JSON.parse(raw),
      (k,v) => /token|key|secret|password|credential/i.test(k) ? '[masked]' : v, 2) : raw
    fs.writeFileSync(path.join(out, stage+'-'+path.basename(file)+'.txt'), mask(data))
  }
}
if (require.main === module) {
  try { collect('final') } finally {
    const remaining = processes('final')
    assert.equal(remaining.length, 0, 'Installed processes remain (see processes.txt)')
  }
}
module.exports = { install, root, out, mask, processes, collect }
