import { create } from 'zustand'
import type { SceneImagesStatePayload } from '../contract/events'

/**
 * Whether scene images can be made this session, as the server last sent it (memory only).
 * The server turns them off only when the account cannot use the image models, until the next
 * launch or a new OpenAI key; any other failure leaves the button usable. `notice` holds the popup text to show once.
 */
export const useSceneImages = create<{
  available: boolean
  tooltip: string | null
  notice: string | null
  receive: (payload: SceneImagesStatePayload) => void
  dismissNotice: () => void
}>((set) => ({
  available: true,
  tooltip: null,
  notice: null,
  receive: (payload) =>
    set({
      available: payload.available,
      tooltip: payload.available ? null : payload.tooltip ?? null,
      ...(payload.notify && !payload.available && payload.message ? { notice: payload.message } : {}),
      ...(payload.available ? { notice: null } : {}),
    }),
  dismissNotice: () => set({ notice: null }),
}))
