import { app, BrowserWindow, dialog, ipcMain, Menu, shell } from 'electron'
import { autoUpdater } from 'electron-updater'
import { execFile, spawn } from 'node:child_process'
import * as fs from 'node:fs'
import * as http from 'node:http'
import * as path from 'node:path'
import { HEALTH_PATH, LAST_PORT_FILE_PARTS, LOCAL_HOST, PORT_FILE_PARTS, SHUTDOWN_PATH, TOKEN_HEADER } from './contract'
import { Lifecycle, type ChildHandle, type Status } from './lifecycle'
import { buildMenu } from './menu'
import { lockedPreferences } from './prefs'
import { installSecurity } from './security'
import { childEnv, devPython, forceKillCommand, LineSplitter, newToken, parseHealth, serverCommand } from './serverSpawn'
import { statusPageUrl } from './statusPage'
import { blockingProcesses, Updater, updatesEnabled, type RunningProcess } from './updater'

const dataDir = path.join(app.getPath('appData'), 'NeverEndingQuest')
const logsDir = path.join(dataDir, 'logs')
const portFile = path.join(dataDir, ...PORT_FILE_PARTS)
const lastPortFile = path.join(dataDir, ...LAST_PORT_FILE_PARTS)
const desktopLog = path.join(logsDir, 'desktop.log')
const serverLog = path.join(logsDir, 'server.log')
const repoRoot = path.resolve(__dirname, '..', '..')
const LOG_ROTATE_BYTES = 5 * 1024 * 1024

// Chromium's own profile lives in a subfolder so it never mixes with saves at the data root.
app.setPath('userData', path.join(dataDir, 'desktop'))

function rotate(file: string): void {
  try {
    if (fs.statSync(file).size > LOG_ROTATE_BYTES) fs.renameSync(file, `${file}.1`)
  } catch { /* no log yet */ }
}

function log(msg: string): void {
  try { fs.appendFileSync(desktopLog, `${new Date().toISOString()} ${msg}\n`) } catch { /* logging never stops the app */ }
}

function request(method: 'GET' | 'POST', port: number, urlPath: string, token: string): Promise<{ status: number, body: string } | null> {
  return new Promise(resolve => {
    const req = http.request({ host: LOCAL_HOST, port, path: urlPath, method, headers: { [TOKEN_HEADER]: token }, timeout: 5000 }, res => {
      let body = ''
      res.setEncoding('utf8')
      res.on('data', chunk => { if (body.length < 65536) body += chunk })
      res.on('end', () => resolve({ status: res.statusCode ?? 0, body }))
      res.on('error', () => resolve(null))
    })
    req.on('timeout', () => req.destroy())
    req.on('error', () => resolve(null))
    req.end()
  })
}

let mainWindow: BrowserWindow | null = null
let statusWindow: BrowserWindow | null = null
let exiting = false

function spawnServer(token: string, port: number | null, switchingHero: boolean): ChildHandle {
  const cmd = serverCommand({
    packaged: app.isPackaged,
    resourcesPath: process.resourcesPath,
    repoRoot,
    dataDir,
    python: devPython(process.env),
    port,
  })
  const env = childEnv(process.env, token)
  env.NEQ_SWITCH_HERO = switchingHero ? '1' : '0'
  // Argv and env key names only; values (the token above all) never reach a log.
  log(`spawn ${cmd.file} ${cmd.args.join(' ')} env-keys=${Object.keys(env).sort().join(',')}`)
  rotate(serverLog)
  const out = fs.createWriteStream(serverLog, { flags: 'a' })
  // Off Windows (dev only) the server gets its own process group so Force quit can kill the whole tree.
  const detached = process.platform !== 'win32'
  const child = spawn(cmd.file, cmd.args, { cwd: cmd.cwd, env, windowsHide: true, detached, stdio: ['ignore', 'pipe', 'pipe'] })
  const splitter = new LineSplitter()
  const lineCbs: ((line: string) => void)[] = []
  const exitCbs: ((code: number | null) => void)[] = []
  child.stdout.setEncoding('utf8')
  child.stdout.on('data', (chunk: string) => {
    out.write(chunk)
    for (const line of splitter.push(chunk)) for (const cb of lineCbs) cb(line)
  })
  child.stderr.on('data', chunk => out.write(chunk))
  let exited = false
  const fireExit = (code: number | null) => {
    if (exited) return
    exited = true
    out.end()
    for (const cb of exitCbs) cb(code)
  }
  child.on('exit', code => fireExit(code))
  child.on('error', err => {
    log(`spawn failed: ${err.message}`)
    fireExit(null)
  })
  return {
    pid: child.pid,
    onExit: cb => exitCbs.push(cb),
    onStdoutLine: cb => lineCbs.push(cb),
  }
}

function forceKill(pid: number): void {
  const cmd = forceKillCommand(pid, process.platform)
  if (cmd) {
    spawn(cmd.file, cmd.args, { windowsHide: true, stdio: 'ignore' }).on('error', err => log(`taskkill failed: ${err.message}`))
  } else {
    try { process.kill(-pid, 'SIGKILL') } catch (err) { log(`kill failed: ${String(err)}`) }
  }
}

// Every process whose image is under the install folder, as "<pid> <name>" lines; null on failure.
function installProcesses(): Promise<RunningProcess[] | null> {
  if (process.platform !== 'win32') return Promise.resolve([])
  const installDir = path.dirname(process.execPath) + path.sep
  const script = "Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($env:NEQ_INSTALL_DIR, 'OrdinalIgnoreCase') } | ForEach-Object { \"$($_.ProcessId) $($_.Name)\" }"
  return new Promise(resolve => {
    execFile('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', script],
      { windowsHide: true, timeout: 30_000, env: { ...process.env, NEQ_INSTALL_DIR: installDir } }, (err, stdout) => {
        if (err) {
          log(`install-folder process list failed: ${err.message}`)
          resolve(null)
          return
        }
        resolve(blockingProcesses(stdout.split(/\r?\n/), path.basename(process.execPath)))
      })
  })
}

function readAppPackage(): { neqUpdates?: unknown } {
  try { return JSON.parse(fs.readFileSync(path.join(app.getAppPath(), 'package.json'), 'utf8')) as { neqUpdates?: unknown } } catch { return {} }
}

function showStatus(kind: Status, elapsed: number): void {
  if (!statusWindow || statusWindow.isDestroyed()) {
    statusWindow = new BrowserWindow({ width: 520, height: 280, resizable: false, show: false, title: 'NeverEndingQuest', webPreferences: lockedPreferences() })
    statusWindow.on('close', event => {
      if (!exiting && lifecycle.requestQuit()) event.preventDefault()
    })
    statusWindow.once('ready-to-show', () => statusWindow?.show())
  }
  void statusWindow.loadURL(statusPageUrl(kind, elapsed))
  if (kind.startsWith('closing') && mainWindow && !mainWindow.isDestroyed()) mainWindow.hide()
  if (statusWindow.isVisible()) statusWindow.focus()
}

function showGame(url: string): void {
  if (!mainWindow || mainWindow.isDestroyed()) {
    mainWindow = new BrowserWindow({
      width: 1400,
      height: 900,
      show: false,
      title: 'NeverEndingQuest',
      webPreferences: lockedPreferences(path.join(__dirname, 'preload.js')),
    })
    // Only the game window's close quits; the /toolkit popup closes on its own.
    mainWindow.on('close', event => {
      if (!exiting && lifecycle.requestQuit()) event.preventDefault()
    })
    // Windows logoff or shutdown: ask the server to save; the OS sets the deadline from here.
    mainWindow.on('session-end', () => { lifecycle.requestQuit() })
  }
  // Also the reload after a Load or Reset relaunch, possibly at a new port (origin, CSP and token
  // header follow lifecycle.port).
  mainWindow.webContents.once('did-finish-load', () => {
    mainWindow?.show()
    if (statusWindow && !statusWindow.isDestroyed()) statusWindow.hide()
  })
  void mainWindow.loadURL(url)
}

// Reserved desktop startup statuses from core/nql/apply.py.
const startupDiagnoses = new Map<number | null, string>([
  [78, 'NeverEndingQuest cannot start: the rules engine is missing. It runs on Windows x86-64 and Linux x86-64.'],
  [79, 'NeverEndingQuest cannot start: the rules engine is not built for this machine. It runs on Windows x86-64 and Linux x86-64.'],
  [80, 'NeverEndingQuest cannot start: the rules engine is not executable. It runs on Windows x86-64 and Linux x86-64.'],
])

async function serverDialog(message: string, diagnosis?: string): Promise<void> {
  for (;;) {
    const { response } = await dialog.showMessageBox({
      type: 'error',
      title: 'NeverEndingQuest',
      message,
      detail: `${diagnosis === undefined ? '' : diagnosis + '\n\n'}The log is in ${logsDir}`,
      buttons: ['Restart', 'Open logs', 'Quit'],
      defaultId: 0,
      cancelId: 2,
    })
    if (response === 0) {
      lifecycle.restart()
      return
    }
    if (response === 1) {
      await shell.openPath(logsDir)
      continue
    }
    exitApp(0)
    return
  }
}

function exitApp(code: number): void {
  exiting = true
  app.exit(code)
}

const lifecycle = new Lifecycle({
  newToken,
  deletePortFile: () => fs.rmSync(portFile, { force: true }),
  readPortFile: () => {
    try { return fs.readFileSync(portFile, 'utf8') } catch { return null }
  },
  readLastPort: () => {
    try {
      return { kind: 'text', body: fs.readFileSync(lastPortFile, 'utf8') }
    } catch (err) {
      return (err as NodeJS.ErrnoException).code === 'ENOENT' ? { kind: 'missing' } : { kind: 'unreadable' }
    }
  },
  writeLastPort: port => {
    try {
      fs.writeFileSync(`${lastPortFile}.tmp`, `${port}\n`)
      fs.renameSync(`${lastPortFile}.tmp`, lastPortFile)
    } catch (err) {
      log(`last-port not saved: ${String(err)}`)
    }
  },
  spawnServer,
  getHealth: async (port, token) => {
    const res = await request('GET', port, HEALTH_PATH, token)
    return res && res.status === 200 ? res.body : null
  },
  postShutdown: async (port, token) => {
    const res = await request('POST', port, SHUTDOWN_PATH, token)
    return res !== null && res.status >= 200 && res.status < 300
  },
  forceKill,
  schedule: (fn, ms) => { setTimeout(fn, ms) },
  now: () => Date.now(),
  log,
  ui: {
    status: showStatus,
    showGame,
    startFailed: code => void serverDialog("NeverEndingQuest's game server could not start.", startupDiagnoses.get(code)),
    serverStopped: () => {
      if (mainWindow && !mainWindow.isDestroyed()) mainWindow.hide()
      void serverDialog("NeverEndingQuest's game server stopped.")
    },
    exit: code => void updater.onExit(code, lifecycle.cleanShutdown),
  },
})

const updatesOn = updatesEnabled(app.isPackaged, readAppPackage())
const updater = new Updater({
  enabled: updatesOn,
  check: () => { autoUpdater.checkForUpdates().catch((err: unknown) => log(`update check failed: ${String(err)}`)) },
  health: async () => {
    if (lifecycle.phase !== 'ready' || lifecycle.port === null) return null
    const res = await request('GET', lifecycle.port, HEALTH_PATH, lifecycle.token)
    return res && res.status === 200 ? parseHealth(res.body) : null
  },
  offer: async version => {
    const options = {
      type: 'info' as const,
      title: 'NeverEndingQuest',
      message: `NeverEndingQuest ${version} is ready to install.`,
      detail: 'The game saves and closes, then the update installs. Installing takes a minute or two; the app reopens by itself. Choose Later to install it the next time you quit.',
      buttons: ['Update and restart', 'Later'],
      defaultId: 0,
      cancelId: 1,
    }
    const parent = mainWindow && !mainWindow.isDestroyed() && mainWindow.isVisible() ? mainWindow : null
    const { response } = parent ? await dialog.showMessageBox(parent, options) : await dialog.showMessageBox(options)
    return response === 0
  },
  requestQuit: () => { lifecycle.requestQuit() },
  installProcesses,
  waiting: async running => {
    const { response } = await dialog.showMessageBox({
      type: 'warning',
      title: 'NeverEndingQuest',
      message: 'Waiting for NeverEndingQuest to close',
      detail: `The update installs once these have closed: ${running.map(p => p.name).join(', ')}.`,
      buttons: ['Close them and update', 'Keep waiting', 'Quit without updating'],
      defaultId: 1,
      cancelId: 1,
    })
    return response === 0 ? 'close' : response === 2 ? 'quit' : 'wait'
  },
  kill: pids => { for (const pid of pids) forceKill(pid) },
  install: (silent, runAfter) => {
    exiting = true
    autoUpdater.quitAndInstall(silent, runAfter)
  },
  exit: exitApp,
  schedule: (fn, ms) => { setTimeout(fn, ms) },
  log,
})

if (!app.requestSingleInstanceLock()) {
  app.exit(0)
} else {
  app.on('second-instance', () => {
    const win = mainWindow && !mainWindow.isDestroyed() && mainWindow.isVisible() ? mainWindow : statusWindow
    if (win && !win.isDestroyed()) {
      if (win.isMinimized()) win.restore()
      win.show()
      win.focus()
    }
  })

  // Windows closing on their own (the toolkit popup, the status window hiding) never ends the app.
  app.on('window-all-closed', () => { /* the lifecycle decides when to exit */ })

  app.on('before-quit', event => {
    if (exiting) return
    if (lifecycle.requestQuit()) event.preventDefault()
  })

  void app.whenReady().then(() => {
    for (const dir of [dataDir, logsDir, path.dirname(portFile)]) fs.mkdirSync(dir, { recursive: true })
    rotate(desktopLog)
    log(`desktop ${app.getVersion()} start packaged=${app.isPackaged}`)

    installSecurity({ port: () => lifecycle.port, token: () => lifecycle.token })

    const fromGamePage = (event: Electron.IpcMainInvokeEvent) =>
      mainWindow !== null && event.sender === mainWindow.webContents
      && event.senderFrame !== null && new URL(event.senderFrame.url).pathname.startsWith('/play/')
    ipcMain.handle('neq:open-data-folder', event => { if (fromGamePage(event)) void shell.openPath(dataDir) })
    ipcMain.handle('neq:open-logs', event => { if (fromGamePage(event)) void shell.openPath(logsDir) })

    Menu.setApplicationMenu(buildMenu({
      dataDir,
      logsDir,
      serverVersion: () => lifecycle.serverVersion,
      quit: () => { lifecycle.requestQuit() },
      forceQuit: () => lifecycle.forceQuit(),
      closing: () => lifecycle.phase === 'quitting',
    }))

    lifecycle.start()

    // GitHub releases of this repo (app-update.yml), published ones only; prereleases only for a
    // prerelease build. The download is not installed until the player quits (updater.ts).
    if (updatesOn) {
      autoUpdater.autoDownload = true
      autoUpdater.autoInstallOnAppQuit = false
      autoUpdater.logger = {
        info: (m: unknown) => log(`updater: ${String(m)}`),
        warn: (m: unknown) => log(`updater warn: ${String(m)}`),
        error: (m: unknown) => log(`updater error: ${String(m)}`),
        debug: () => {},
      }
      autoUpdater.on('update-downloaded', info => { void updater.downloaded(info.version) })
      autoUpdater.on('error', err => log(`updater error: ${err.message}`))
      updater.start()
    }
  })
}
