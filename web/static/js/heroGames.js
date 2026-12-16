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
    let state = { canCreate: false, screen: null, heroes: [], active: null, ready: false, blocked: false }
    let socket, pair, operation, timer, deadline, startAfterReload, refreshId = 0
    let original = false, destination, proven = false
    const readers = new Set()
    const draftKey = 'neq_hero_drafts'
    function savedDrafts() {
        try {
            const rows = JSON.parse(sessionStorage.getItem(draftKey) || '[]')
            return Array.isArray(rows) ? rows : []
        } catch { return [] }
    }
    function recover(row) {
        return savedDrafts().filter(d => d && typeof d.text === 'string' && d.active === row.id)
            .map(d => d.text).join('\n')
    }
    function leave(start) {
        clearTimeout(timer)
        // No navigation until the old tab has a readable copy, including
        // unacknowledged lines. Never populate another game's composer.
        if (state.screen === 'stale') return
        destination = start
        const text = Array.from(readers, read => read()).filter(Boolean).join('\n')
        if (start && !text) return reload(start)
        publish({ screen: 'stale', blocked: true, ready: false, recovery: text })
    }
    function reopen() {
        if (state.recovery) {
            try {
                const drafts = savedDrafts()
                drafts.push({ active: pair?.active ?? null, generation: pair?.generation ?? 0, text: state.recovery })
                sessionStorage.setItem(draftKey, JSON.stringify(drafts))
            } catch { return } // Keep the copy visible if storage is unavailable.
        }
        reload(destination)
    }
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
    function bind(current) {
        if (pair) return same(current, pair)
        if (original && current.generation !== 0) {
            // This tab predates enrollment. Identify its draft by the
            // original ID, never by the newly active game or a name.
            if (current.original) pair = Object.freeze({ active: current.original, generation: 0 })
            return false
        }
        if (current.active === null) {
            original = current.generation === 0
            return original
        }
        pair = Object.freeze({ active: current.active, generation: current.generation })
        original = false
        try {
            const raw = sessionStorage.getItem(startKey)
            sessionStorage.removeItem(startKey)
            startAfterReload = raw && same(JSON.parse(raw), pair)
        } catch { /* manual Start */ }
        return true
    }
    function refresh() {
        if (!socket?.connected || state.screen === 'stale') return
        const request = ++refreshId
        socket.timeout(10000).emit('list_heroes', (err, result) => {
            if (request !== refreshId || !socket.connected) return
            if (err || result?.status !== 'ok') {
                // Losing a picker read cannot revoke a proven live game.
                if (proven) operation = null
                const screen = state.screen || !proven ? 'unavailable' : null
                publish({ screen, ready: false, blocked: !proven })
                return
            }
            const { active, generation, heroes, last, switching } = result
            const current = { active, generation }
            if (!bind({ ...current, original: heroes[0]?.id })) {
                clearTimeout(timer)
                if (operation && last?.id === operation.operation_id && last.applied &&
                    active === last.target && generation === operation.generation + 1) {
                    leave(current)
                } else {
                    // Another tab switched. Keep this document's drafts visible
                    // until the player explicitly chooses to reopen the game.
                    leave()
                }
                return
            }
            proven = true
            const available = { active, heroes, ready: true, blocked: false,
                canCreate: heroes.length > 0 && !heroes.some(row => row.draft || row.unavailable) }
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
        if (state.screen === 'stale') return
        ++refreshId
        deadline = Date.now() + 30000
        publish({ screen: 'opening', blocked: true })
        later()
    }
    function attach(client, enabled, current) {
        if (state.screen === 'stale') return
        proven = false
        if (!enabled) {
            if (pair || original) leave()
            return
        }
        if (!socket) {
            socket = client
            socket.on('hero_selection_changed', watch)
            socket.on('disconnect', () => {
                clearTimeout(timer)
                proven = false
                if (state.screen === 'opening') later()
                ++refreshId
                publish({ blocked: true })
            })
        }
        deadline = Date.now() + 30000
        ++refreshId
        if (current && Number.isSafeInteger(current.generation) && current.generation >= 0 &&
            ((current.active === null && current.generation === 0) || typeof current.active === 'string')) {
            if (bind(current)) {
                proven = true
                if (!operation && state.screen !== 'opening') {
                    publish({ active: current.active, ready: true, blocked: false,
                        canCreate: current.generation === 0 && current.can_create === true })
                    if (current.generation === 0) return
                }
            } else if (!operation) return leave()
        } else publish({ blocked: true })
        if (socket.connected) refresh()
        else socket.once('connect', refresh)
    }
    function change(target) {
        if (!pair || state.blocked || !socket.connected || state.screen === 'opening') return
        ++refreshId
        const request = operation = { ...pair, operation_id: id(), ...(target ? { target } : {}) }
        publish({ screen: 'opening', blocked: true })
        socket.timeout(30000).emit(target ? 'select_hero' : 'create_hero', request, (err, reply) => {
            if (request !== operation || state.screen === 'stale') return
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
        if (state.screen === 'stale') return reopen()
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
        if (!socket || (original && !state.blocked)) return fetch(url, options)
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
        words, attach, refresh, show, change, retry, write, stale, post, recover,
        draftReader(read) { readers.add(read); return () => readers.delete(read) },
        onPlay() {
            if (pair?.generation) refresh()
            else if (state.heroes.length) publish({ heroes: [] })
        },
        snapshot: () => state, binding: () => pair, managed: () => !!socket,
        takeStart() {
            if (!startAfterReload || !state.ready || state.blocked) return false
            startAfterReload = false
            return true
        },
        subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn) },
        label(row, index) {
            const numbered = !row.name || state.heroes.some(other => other.id !== row.id && other.name === row.name)
            return [numbered && `Hero ${index + 1}`, row.name, row.module,
                row.modified && new Date(row.modified * 1000).toLocaleDateString()].filter(Boolean).join(' · ')
        },
    }
})()
