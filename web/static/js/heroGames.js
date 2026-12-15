// Shared by the React bundle and both classic pages. A document has one
// immutable game binding. A different binding requires a fresh document.
window.neqHeroes = (() => {
    const words = {
        create: 'New hero', list: 'Heroes', confirm: 'Start a new hero?',
        explain: 'Your current hero and their adventure will be kept. You can return to them under Heroes.',
        accept: 'Start fresh', cancel: 'Cancel', current: 'Current', draft: 'Finish setup',
        play: 'Continue', opening: 'Opening your game…', retry: 'Try again',
        busy: 'The game is busy or has changed. Try again.',
        failed: "We couldn't open that game. Your current game is still here.",
        unavailable: "We couldn't open your game. Try again.",
    }
    const listeners = new Set()
    let state = { screen: null, heroes: [], active: null, ready: false, blocked: false }
    let socket, pair, operation, timer, deadline, startAfterReload, refreshId = 0
    const startKey = 'neq_hero_start_once'
    const publish = patch => {
        state = { ...state, ...patch }
        listeners.forEach(fn => fn())
    }
    const same = (a, b) => a.active === b.active && a.generation === b.generation
    const id = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
        n => n.toString(16).padStart(2, '0')).join('')
    const later = () => {
        clearTimeout(timer)
        timer = socket.connected ? setTimeout(refresh, 850)
            : setTimeout(() => publish({ screen: 'unavailable', blocked: true }), 30000)
    }
    function reload(start) {
        if (start) {
            try { sessionStorage.setItem(startKey, JSON.stringify(start)) } catch { /* manual Start */ }
        }
        location.reload()
    }
    function refresh() {
        if (!socket?.connected || state.screen === 'stale') return
        const request = ++refreshId
        socket.timeout(10000).emit('list_heroes', (err, result) => {
            if (request !== refreshId || !socket.connected) return
            if (err || result?.status !== 'ok') {
                publish({ screen: 'unavailable', blocked: true })
                return
            }
            const { active, generation, heroes, last, switching } = result
            const current = { active, generation }
            if (!pair) {
                pair = Object.freeze(current)
                try {
                    const raw = sessionStorage.getItem(startKey)
                    sessionStorage.removeItem(startKey)
                    startAfterReload = raw && same(JSON.parse(raw), pair)
                } catch { /* manual Start */ }
            }
            if (!same(current, pair)) {
                clearTimeout(timer)
                if (operation && last?.id === operation.operation_id && last.applied &&
                    active === last.target && generation === operation.generation + 1) {
                    reload(current)
                } else {
                    // Another tab switched. Keep this document's drafts visible
                    // until the player explicitly chooses to reopen the game.
                    publish({ screen: 'stale', blocked: true, ready: false })
                }
                return
            }
            const available = { active, heroes, ready: true, blocked: false }
            if (switching) {
                if (Date.now() >= deadline) return publish({ screen: 'unavailable', blocked: true })
                publish({ ...available, screen: 'opening', blocked: true })
                later()
                return
            }
            clearTimeout(timer)
            const completed = operation && last?.id === operation.operation_id
            if (completed || state.screen === 'opening') {
                operation = null
                publish({ ...available, screen: completed && !last.applied ? 'failed' : 'busy' })
            } else {
                publish({ ...available, screen: state.screen === 'unavailable' ? null : state.screen })
            }
        })
    }
    function watch() {
        ++refreshId
        deadline = Date.now() + 30000
        publish({ screen: 'opening', blocked: true })
        later()
    }
    function attach(client, enabled) {
        if (!enabled) {
            if (pair) publish({ screen: 'unavailable', blocked: true })
            return
        }
        if (!socket) {
            socket = client
            socket.on('hero_selection_changed', watch)
            socket.on('disconnect', () => {
                clearTimeout(timer)
                if (state.screen === 'opening') later()
                ++refreshId
                publish({ blocked: true })
            })
        }
        deadline = Date.now() + 30000
        publish({ blocked: true })
        if (socket.connected) refresh()
        else socket.once('connect', refresh)
    }
    function change(target) {
        if (!pair || state.blocked || !socket.connected || state.screen === 'opening') return
        ++refreshId
        const request = operation = { ...pair, operation_id: id(), ...(target ? { target } : {}) }
        publish({ screen: 'opening', blocked: true })
        socket.timeout(30000).emit(target ? 'select_hero' : 'create_hero', request, (err, reply) => {
            if (request !== operation) return
            if (err || reply?.status === 'restarting' || reply?.status === 'finished') {
                watch()
            } else {
                operation = null
                publish({ screen: reply?.status === 'busy' ? 'busy' : 'failed', blocked: false })
                refresh()
            }
        })
    }
    function show(screen) {
        if (state.blocked || state.screen === 'opening') return
        publish({ screen })
        if (screen) refresh()
    }
    function retry() {
        if (state.screen === 'stale') return reload()
        deadline = Date.now() + 30000
        if (socket?.connected) refresh()
        else socket?.connect()
    }
    function stale(reply) {
        if (reply?.status === 'stale' && !state.blocked) {
            publish({ screen: 'busy' })
            refresh()
        }
    }
    function write(event, payload, callback) {
        if (!socket?.connected || !pair || state.blocked) return false
        socket.emit(event, { ...payload, ...pair }, callback || stale)
        return true
    }
    async function post(url, options) {
        if (!socket) return fetch(url, options)
        if (!pair || state.blocked) throw new Error(words.busy)
        const headers = new Headers(options.headers)
        headers.set('X-NEQ-Hero', pair.active)
        headers.set('X-NEQ-Generation', String(pair.generation))
        const response = await fetch(url, { ...options, headers })
        if (response.status === 409 && (await response.clone().json().catch(() => null))?.status === 'stale') {
            stale({ status: 'stale' })
        }
        return response
    }
    return {
        words, attach, refresh, show, change, retry, write, stale, post,
        snapshot: () => state, binding: () => pair,
        takeStart() {
            if (!startAfterReload || !state.ready || state.blocked) return false
            startAfterReload = false
            return true
        },
        subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn) },
        label(row, index) {
            return [row.name || `Hero ${index + 1}`, row.module,
                row.modified && new Date(row.modified * 1000).toLocaleDateString()].filter(Boolean).join(' · ')
        },
    }
})()
