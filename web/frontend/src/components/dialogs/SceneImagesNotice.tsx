import { useRef } from 'react'
import { createPortal } from 'react-dom'
import { DialogShell, dialogButtonPrimary } from './DialogShell'
import { useSceneImages } from '../../stores/sceneImages'

/** The popup shown once when the server turns scene images off for this session. */
export function SceneImagesNotice() {
  const notice = useSceneImages((s) => s.notice)
  const dismiss = useSceneImages((s) => s.dismissNotice)
  const okRef = useRef<HTMLButtonElement>(null)
  if (!notice) return null
  return createPortal(
    <DialogShell title="Scene images" onClose={dismiss} initialFocusRef={okRef}>
      <p role="alert">{notice}</p>
      <div className="neq-dialog-buttons-parity">
        <button ref={okRef} type="button" className={dialogButtonPrimary} onClick={dismiss}>OK</button>
      </div>
    </DialogShell>, document.body,
  )
}
