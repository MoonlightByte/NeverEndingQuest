import { heroes } from '../../services/heroes'
import { usePhone } from '../mobile/phoneContext'
import { MobileCheck } from '../mobile/MobileDice'
import { useRulesRoll } from '../../stores/rulesRoll'
import { useInputSuggestion } from '../../stores/inputSuggestion'
import { useUnsentLine, type ReturnedLine } from '../../stores/unsentLine'
import { returnedWords } from '../../stores/returnedWords'
import { useAllowance } from '../../stores/allowance'
import { RulesRollPanel } from '../log/RulesRollPanel'
/**
 * InputBar -- player text input + Send button (plan Task 4.4b).
 * Emits user_input via the socket service; the server echoes it back as
 * game_output type user-input (web_interface.py handle_user_input), so
 * there is no local echo. Locked while session.isProcessing, with the
 * progress presented above the input, leaving its prompt and draft stable.
 * #1732: a line the server never acknowledged comes back to the box with a
 * note (stores/unsentLine); it is not sent again by itself.
 * #2577: until then its words stand above the box, so a line never vanishes.
 */
import { useEffect, useId, useRef, useState, useSyncExternalStore } from 'react'
import { emitC } from '../../services/socket'
import { PhoneActivity } from '../mobile/PhoneActivity'
import { useSession, useWorld } from '../../stores'
import { useConnectionNotice } from '../../stores/connectionNotices'
import { useTurnStatus } from './turnStatus'
import { ThinkingMist, useDmBusy } from './ThinkingMist'
import { useComposerGating } from '../../modes/useComposerGating'
import { useEmberDesktop } from '../layout/EmberPresentation'
import { EmberIcon } from '../layout/EmberIcon'

/** #1990: the line under the box while it holds the words given back after a turn the game could not carry out. */
export const RETURNED_WORDS_HINT = 'Your last action is back here; press Send to try again.'

const NOT_SENT = 'Not sent: the connection to the game dropped. Your line is back in the box'
const CONNECTION_NOTICE = `${NOT_SENT}; press Send to try again.`
const UNSENT_NOTICE = 'Your line is back in the box. Check the question before sending it again.'

// An ordinary receipt lands well within this time, and the line is in the story.
const RECEIPT_MS = 350

function WaitingLines() {
  const waiting = useUnsentLine((s) => s.waiting)
  const connected = useSession((s) => s.connected)
  const noteClosed = useConnectionNotice((s) => s.closed)
  const some = waiting.length > 0
  const [late, setLate] = useState(false)
  useEffect(() => {
    if (!some) return
    const timer = window.setTimeout(() => setLate(true), RECEIPT_MS)
    return () => { window.clearTimeout(timer); setLate(false) }
  }, [some])
  if (!some && noteClosed && !connected) return <p className="neq-turn-status" role="status">Waiting for the connection</p>
  if (!some || !late) return null
  return <div className="neq-input-waiting" role="status">
    {waiting.map(({ id, input }) => <p key={id} className="neq-turn-status">{`${connected ? 'Sending' : 'Waiting for the connection'}: ${input}`}</p>)}
  </div>
}

const heroId = () => heroes.binding()?.active ?? null

// Restore the generated suffix separately even when several receipts were
// lost together. A later card submission invalidates only generated text.
function recover(lines: ReturnedLine[]) {
  const { trayGeneration, trayDraft } = useRulesRoll.getState()
  const trays = lines.flatMap(({ origin }) => origin?.generation === trayGeneration ? [origin.tray] : [])
  if (trays.length) {
    if (trayDraft) trays.push(trayDraft)
    useRulesRoll.setState({ trayDraft: trays.length === 1 ? trays[0] : { text: trays.map(t => t.text).join(' ') } })
  }
  const text = lines.map(line => line.origin?.typed ?? line.input).filter(Boolean).join(' ')
  // A newer tray in the box is not evidence that this handback restored anything.
  return trays.length || text.trim() ? text : null
}

export function InputBar() {
  const ember = useEmberDesktop()
  const mobile = usePhone()?.active
  const turnStatus = useTurnStatus()
  const retryingTurn = useSession(s => s.isProcessing && s.wait?.retryingTurn === true)
  const dmBusy = useDmBusy()
  const gating = useComposerGating()
  const playing = useSession(s => s.mode === 'play')
  // A started game that stands nowhere yet: its hero is being made, and the guide asks.
  const nowhere = useWorld(s => !s.location?.currentLocation)
  const making = useSession(s => s.mode === 'starting' && s.startupStatus === 'in_progress') && nowhere
  const rulesRoll = useRulesRoll((s) => s.prompt)
  const combatRoll = useRulesRoll((s) => s.combat)
  // #214: background welcome liveness - presentational, never locks input.
  // (The lock/canSend gate itself lives in useComposerGating, which already
  // folds in destructiveAction + the #214 startup lifecycle -- see useUiMode.)
  // Keep the tray suffix separate so retiring a roll never removes typed words.
  const [typed, setDraft] = useState('')
  const tray = useRulesRoll(s => s.trayDraft)
  const trayHeld = useRulesRoll(s => s.trayHeld)
  const draft = tray ? (typed.trim() ? `${typed.trimEnd()} ${tray.text}` : tray.text) : typed
  const edit = (value: string) => {
    // Any edit makes the entire resulting line the player's own.
    useRulesRoll.getState().clearTray()
    setDraft(value)
  }
  // #1990: the current draft for effects, read outside any setDraft updater.
  const draftRef = useRef(draft)
  draftRef.current = draft
  useEffect(() => heroes.draftReader(() => draftRef.current), [])
  // #1990: the returned words this box took; the hint shows only while the box holds exactly them.
  const [offered, setOffered] = useState<string | null>(null)
  // #2577: the box holds words the game gave back to this owner; the tab keeps them until they are sent or cleared.
  const [given, setGiven] = useState<string>()
  const connected = useSession(s => s.connected)
  const server = useSession(s => s.inputServerInstance)
  const hero = useSyncExternalStore(heroes.subscribe, heroId)
  const owner = hero ?? (heroes.managed() ? '' : server)
  const hintId = useId()
  const forgotten = useInputSuggestion((s) => s.forgotten)
  const inputRef = useRef<HTMLInputElement | null>(null)
  const areaRef = useRef<HTMLTextAreaElement>(null)
  useEffect(() => {
    const area = areaRef.current
    if (!area) return
    area.style.height = 'auto'
    area.style.height = Math.min(area.scrollHeight, 108) + 'px'
  }, [draft, mobile])
  const suggestion = useInputSuggestion((s) => s.suggestion)
  const unsentLines = useUnsentLine((s) => s.lines)
  const [unsent, setUnsent] = useState('')
  useEffect(() => {
    if (tray) inputRef.current?.focus()
  }, [tray])
  // #882: an offered action fills an empty draft only; a typed draft stays.
  // #1990: decided here from the current draft, then both setters; a typed draft
  // keeps its hint state, so an earlier hint stays only while still true.
  useEffect(() => {
    if (suggestion === null) return
    const taken = useInputSuggestion.getState().take()
    if (!taken?.text || draftRef.current.trim()) return
    setDraft(taken.text)
    setOffered(taken.reason === 'lost_words' ? taken.text : null)
    setGiven(taken.reason === 'lost_words' ? owner : undefined)
  }, [suggestion])
  // #1990: Load, Reset or a new game drops the hint; the box text stays.
  const seenForgotten = useRef(forgotten)
  useEffect(() => {
    if (seenForgotten.current === forgotten) return
    seenForgotten.current = forgotten
    setOffered(null)
    setGiven(undefined)
    returnedWords.drop()
  }, [forgotten])
  useEffect(() => {
    const kept = connected && owner !== undefined ? returnedWords.read(owner) : null
    if (!kept || draftRef.current.trim()) return
    setDraft(kept.text)
    setOffered(kept.last ? kept.text : null)
    setGiven(owner)
  }, [connected, owner])
  useEffect(() => {
    if (given === undefined) return
    if (typed.trim()) returnedWords.keep(given, { text: typed, last: typed === offered })
    else {
      returnedWords.drop()
      setGiven(undefined)
    }
  }, [given, typed, offered])

  // #2072 (a1 c): a line the server refused for the play allowance comes back only into an empty box;
  // anything typed since is never overwritten.
  const refusedLine = useAllowance((s) => s.refused)
  useEffect(() => {
    if (refusedLine === null) return
    const line = useAllowance.getState().takeRefused()
    if (!line || draftRef.current.trim()) return
    const text = recover([line])
    if (text === null) return
    setDraft(text)
    setGiven(owner)
  }, [refusedLine])

  // #1732: the unacknowledged line goes back in front of anything typed since.
  useEffect(() => {
    if (!unsentLines.length) return
    const lines = useUnsentLine.getState().take()
    if (!lines.length) return
    const text = recover(lines)
    if (text === null) return
    if (text) setDraft((typed) => typed.trim() ? `${text} ${typed.trimStart()}` : text)
    setGiven(owner)
    setUnsent(useUnsentLine.getState().stale ? UNSENT_NOTICE : CONNECTION_NOTICE)
  }, [unsentLines])

  // A card answers a roll without sending the draft. Retire the alert when
  // the box is cleared, even if the next line is typed before the next Send.
  useEffect(() => {
    if (unsent && !draft.trim()) setUnsent('')
  }, [draft, unsent])

  // The legacy client places focus in the command field as soon as a live
  // game becomes interactive. Preserve that initial keyboard-ready state.
  useEffect(() => {
    if (gating.locked) inputRef.current?.blur()
    else inputRef.current?.focus()
  }, [gating.locked])

  const send = () => {
    // A socket notification may have retired the tray before React repaints.
    const current = useRulesRoll.getState()
    if (tray && (current.trayHeld || tray !== current.trayDraft)) return
    const input = draft.trim()
    // Legacy may visually re-enable the controls after a failed startup when
    // status processing settles, but sendInput still refuses commands until a
    // game is actually running. Keep that failure-safe behavioral gate even
    // when the visual controls are enabled for exact surface parity.
    if (!input || !gating.canSend) return
    setUnsent('')
    setOffered(null)
    useRulesRoll.getState().clearTray()
    if (tray) {
      emitC('user_input', tray.dice?.length && !typed.trim() ? { input, dice: tray.dice } : { input },
        { typed, tray, generation: current.trayGeneration })
    } else emitC('user_input', { input })
    setDraft('')
  }

  // Nothing asks for Send while Send is grey: the lines above the box say what the game waits for.
  const sendable = gating.canSend && !(tray && trayHeld)
  const returned = offered !== null && draft === offered && sendable
  // #1118 item 4: a waiting check's panel sits above the text input, which stays:
  // the player can answer the check in words, ask a question first, or move on.
  // #1734: the panel is the ask, whether or not the narration asked. The box answers to
  // it without naming the check, and the live line, always rendered, announces it.
  return (
    <>
    <p className="sr-only" aria-live="polite">{rulesRoll ? [`${rulesRoll.label} for ${rulesRoll.characterName}`, rulesRoll.reason].filter(Boolean).join(': ') : ''}</p>
    {combatRoll && <RulesRollPanel key={combatRoll.id} prompt={combatRoll} />}
    {rulesRoll && (mobile ? <MobileCheck key={rulesRoll.id} prompt={rulesRoll} /> : <RulesRollPanel key={rulesRoll.id} prompt={rulesRoll} />)}
    <div className="neq-input-container shrink-0 border-t border-card bg-[#333] p-[10px]">
      <WaitingLines />
      {unsent && <p className="neq-turn-status neq-input-unsent" role="alert">{unsent === CONNECTION_NOTICE && !sendable ? `${NOT_SENT}.` : unsent}</p>}
      {gating.allowanceLine && <p className="neq-turn-status neq-allowance-line" role="status" data-testid="allowance-line">{gating.allowanceLine}</p>}
      {retryingTurn ? <p className="neq-turn-status" role="status">{turnStatus}</p> :
        mobile ? <PhoneActivity busy={dmBusy} status={turnStatus}/> : turnStatus && <p className={dmBusy ? 'neq-turn-status neq-turn-status--busy' : 'neq-turn-status'} role="status"><ThinkingMist />{turnStatus}</p>}
      <div className="flex items-center">
        {mobile ? <textarea rows={1} ref={areaRef} aria-label="Player input" aria-describedby={returned ? hintId : undefined}
          value={draft} disabled={gating.locked} placeholder={making ? 'Type your answer...' : 'What do you do?'}
          onChange={e => edit(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send() } }}
        /> : <input
          ref={inputRef}
          type="text"
          value={draft}
          onChange={(e) => edit(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') send()
          }}
          disabled={gating.locked}
          placeholder={rulesRoll ? `${rulesRoll.faces === 2 ? 'Your rolls' : 'Your roll'}, or what you do next...` : making ? 'Type your answer...' : playing ? 'What do you say or do?' : 'Enter your command...'}
          aria-label="Player input"
          aria-describedby={returned ? hintId : undefined}
          className="neq-input-field min-w-0 flex-1 rounded border border-card bg-page px-3 py-2 font-log text-sm text-primary"
        />}
        <button
          type="button"
          aria-label="Send"
          onPointerDown={mobile ? (e) => {
            // Avoid a keyboard dismissal resizing the viewport between down and click.
            // Dispatch only on click so a cancelled gesture never submits a turn.
            if (areaRef.current === document.activeElement) e.preventDefault()
          } : undefined}
          onClick={send}
          disabled={mobile ? !sendable || !draft.trim() : gating.locked || (!!tray && trayHeld)}
          className="neq-send-button cursor-pointer rounded border-0 bg-[#4caf50] px-5 py-2 font-chrome text-sm font-bold text-white hover:bg-[#45a049] disabled:cursor-not-allowed disabled:bg-[#555]"
        >
          {mobile ? (
            <>
              <span className="sr-only">Send</span>
              <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round">
                <path d="M12 20V4M5 11L12 4L19 11" />
              </svg>
            </>
          ) : <>{ember && <EmberIcon name="send" />}Send</>}
        </button>
      </div>
      {/* #1990: under the box; always rendered, so a screen reader says the hint once; polite, never focus. */}
      <p id={hintId} className={returned ? 'neq-turn-status neq-input-returned' : 'neq-input-returned-empty'} aria-live="polite">{returned ? RETURNED_WORDS_HINT : ''}</p>
    </div>
    </>
  )
}
