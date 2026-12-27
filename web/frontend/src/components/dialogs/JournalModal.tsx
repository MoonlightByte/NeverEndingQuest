import { usePhone } from '../mobile/phoneContext'
import { Journal } from '../mobile/Journal'
import { DialogShell } from './DialogShell'
import { useEffect } from 'react'
import type { ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { emitC } from '../../services/socket'
import { useDialogs, useWorld } from '../../stores'
import type { PlotData } from '../../stores'
import type { QuestPart } from '../../contract/events'
import { useId, useRef } from 'react'
import './dialog-parity.css'
import { useModalLayer } from './useModalLayer'
import { useEmberViewport } from '../layout/useEmberViewport'
import './journal.css'

type PlotPoint = PlotData['plotPoints'][number]

interface SideQuest {
  title: string
  description: string
  status: string
  parts?: QuestPart[]
  partial?: boolean
  lead?: string
}

function phoneDescription(entry: SideQuest) {
  return entry.lead ? [entry.lead, entry.description].filter(Boolean).join(' ') : entry.description
}

function toSideQuests(raw: unknown[] | undefined): SideQuest[] {
  if (!raw) return []
  return raw.flatMap((sq) => {
    if (typeof sq !== 'object' || sq === null) return []
    const r = sq as Record<string, unknown>
    return [
      {
        title: typeof r['title'] === 'string' ? r['title'] : 'Unknown quest',
        description: typeof r['description'] === 'string' ? r['description'] : '',
        status: typeof r['status'] === 'string' ? r['status'] : 'unknown',
        parts: Array.isArray(r['parts']) ? r['parts'] as QuestPart[] : undefined,
        partial: r['partial'] === true,
        lead: typeof r['lead'] === 'string' ? r['lead'] : undefined,
      },
    ]
  })
}

/** #2577: the deeds one quest needs, each as the engine has it on record. */
function QuestParts({ parts, partial }: { parts?: QuestPart[]; partial?: boolean }) {
  if (!parts?.length) return null
  return (
    <div className="neq-journal-parts">
      {!partial && <p className="neq-journal-description">{`${parts.filter((part) => part.state === 'done').length} of ${parts.length} done`}</p>}
      <ul>
        {parts.map((part) => (
          <li key={part.label} data-state={part.state}>
            {part.label}
            {part.state === 'done' ? <span className="sr-only"> (done)</span> : part.state === 'failed' ? ' (failed)' : null}
          </li>
        ))}
      </ul>
    </div>
  )
}

function QuestItem({ quest }: { quest: PlotPoint }) {
  const completed = quest.status === 'completed'
  // Only show side quests the player has discovered.
  const sideQuests = toSideQuests(quest.sideQuests).filter((sq) => sq.status !== 'not started')
  return (
    <article className={`neq-journal-quest ${completed ? 'completed' : ''}`}>
      <h3 className="neq-journal-quest-title">{quest.title}</h3>
      {(!quest.lead || quest.description) && <p className="neq-journal-description">{quest.description}</p>}
      <QuestParts parts={quest.parts} partial={quest.partial} />
      {sideQuests.map((sq) => (
        <div
          key={sq.title}
          className={`neq-journal-quest neq-journal-side-quest ${sq.status === 'completed' ? 'completed' : ''}`}
        >
          <h4 className="neq-journal-quest-title">{sq.title}</h4>
          {(!sq.lead || sq.description) && <p className="neq-journal-description">{sq.description}</p>}
          <QuestParts parts={sq.parts} partial={sq.partial} />
        </div>
      ))}
    </article>
  )
}

function JournalPage({
  heading,
  quests,
  children,
  keyboardScrollable = false,
}: {
  heading: string
  quests: PlotPoint[]
  children?: ReactNode
  keyboardScrollable?: boolean
}) {
  return (
    <section aria-label={heading} className="neq-journal-page" tabIndex={keyboardScrollable ? 0 : undefined}>
      <div className="neq-journal-page-content">
      <h2>{heading}</h2>
      {children}
      {quests.map((quest) => <QuestItem key={quest.id} quest={quest} />)}
      </div>
    </section>
  )
}

/** Keep the original parchment book, with the shared modal ownership contract. */
function DesktopJournal({ children, onClose }: { children: ReactNode; onClose: () => void }) {
  const titleId = useId()
  const overlayRef = useRef<HTMLDivElement>(null)
  const topmost = useModalLayer(overlayRef, onClose)
  return createPortal(
    <div ref={overlayRef} className="neq-journal-overlay neq-journal-overlay-parity neq-journal-desktop"
      role="dialog" aria-modal="true" aria-labelledby={titleId}
      onMouseDown={event => { if (event.target === event.currentTarget && topmost()) onClose() }}>
      <h1 id={titleId} className="sr-only">Adventure Journal</h1>
      <button type="button" className="neq-journal-close" onClick={onClose} aria-label="Close">×</button>
      <div className="neq-journal-book">{children}</div>
    </div>, document.body,
  )
}

function BlankJournalPages({ error = false }: { error?: boolean }) {
  return (
    <>
      <section className="neq-journal-page">
        <div className="neq-journal-page-content">
          {error && (
            <>
              <h2>Journal</h2>
              <p>Could not load quest data.</p>
            </>
          )}
        </div>
      </section>
      <section className="neq-journal-page">
        <div className="neq-journal-page-content" />
      </section>
    </>
  )
}

function JournalModalBody() {
  const mobile = usePhone()?.active
  const ember = useEmberViewport()
  const closeDialog = useDialogs((s) => s.closeDialog)
  const plot = useWorld((s) => s.plot)
  const plotError = useWorld((s) => s.plotError)
  const titleId = useId()
  const dialogRef = useRef<HTMLDivElement>(null)

  // Ask for the latest quest data every time the journal opens.
  useEffect(() => {
    emitC('request_plot_data', undefined)
  }, [])

  // The player only sees quests they have discovered.
  const discovered = (plot?.plotPoints ?? []).filter((q) => q.status !== 'not started')
  const activeQuests = discovered.filter((q) => q.status !== 'completed')
  const completedQuests = discovered.filter((q) => q.status === 'completed')
  // #2127: every main quest of this adventure is closed (the server's moduleComplete).
  const completeLine = plot?.moduleComplete === true
    ? <p className="neq-journal-description" role="status">{`${plot.moduleTitle || 'This adventure'} is complete. Every main quest is closed.`}</p>
    : null
  // #2577: where to go next, from the server's records; absent when it has none to give.
  const leadsNote = plot?.leads?.length
    ? <section aria-label="Leads" className="neq-journal-quest">
      <h3 className="neq-journal-quest-title">Leads</h3>
      {plot.leads.map((line) => <p key={line} className="neq-journal-description">{line}</p>)}
    </section>
    : null

  useEffect(() => {
    if (ember || mobile) return
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.defaultPrevented) closeDialog()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => {
      window.removeEventListener('keydown', onKeyDown)
      previousFocus?.focus()
    }
  }, [closeDialog, ember, mobile])

  const unavailable = !!plotError || plot === null
  if (mobile) return <DialogShell className="mq-journal" title="Adventure Journal" onClose={closeDialog}>
    {plotError ? <p role="alert">Could not load quest data. Close and reopen to retry.</p> : !plot ? <p>Fetching your journal…</p> :
      <>{completeLine}<Journal entries={discovered.flatMap((p,i) => [
        {id:String(i),title:p.title,description:phoneDescription(p),done:p.status==='completed'},
        ...toSideQuests(p.sideQuests).filter(q=>q.status!=='not started').map((q,j)=>({id:i+'-'+j,parent:String(i),title:q.title,description:phoneDescription(q),done:q.status==='completed'}))
      ])}/></>}
  </DialogShell>
  if (ember) return <DesktopJournal onClose={closeDialog}>
    <JournalPage heading="Current Objectives" quests={unavailable ? [] : activeQuests} keyboardScrollable>
      {plotError ? <p role="alert">Could not load quest data. Close and reopen the journal to retry.</p> : plot === null ? <p role="status">Fetching your journal…</p> : discovered.length === 0 ? <p>No discovered quests have been recorded yet.</p> : null}
      {unavailable ? null : <>{completeLine}{leadsNote}</>}
    </JournalPage>
    <JournalPage heading="A Chronicle of Deeds" quests={unavailable ? [] : completedQuests} keyboardScrollable />
  </DesktopJournal>
  return (
    <div
      className="neq-journal-overlay neq-journal-overlay-parity"
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) closeDialog()
      }}
    >
      <h1 id={titleId} className="sr-only">Adventure Journal</h1>
      <button type="button" className="neq-journal-close" onClick={closeDialog} aria-label="Close">×</button>
      <div ref={dialogRef} className="neq-journal-book" tabIndex={-1}>
      {plotError ? (
        <BlankJournalPages error />
      ) : plot === null ? (
        <BlankJournalPages />
      ) : (
        <>
          <JournalPage
            heading="Current Objectives"
            quests={activeQuests}
          >
            {completeLine}{leadsNote}
          </JournalPage>
          <JournalPage
            heading="A Chronicle of Deeds"
            quests={completedQuests}
          />
        </>
      )}
      </div>
    </div>
  )
}

/**
 * Quest journal: two-page book layout fed by plot_data_response -- left page
 * lists active quests, right page the completed ones (plan 4.4e).
 */
export function JournalModal() {
  const open = useDialogs((s) => s.open)
  if (open !== 'journal') return null
  return <JournalModalBody />
}
