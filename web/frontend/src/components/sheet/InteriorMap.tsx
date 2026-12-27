import { useId, type ReactNode } from 'react'
import { SIZE } from './interiorArt'
import { ExplorationFog } from './ExplorationFog'
import { floorTile, type InteriorPlan } from './interiorPlan'
import { FULL_VB, type ViewBox } from './useMapPanZoom'
import './InteriorMap.css'

const pct = (v: number) => (v * 100) / SIZE + '%'
const at = (x: number, y: number) => ({ left: pct(x), top: pct(y) })

interface Props {
  plan: InteriorPlan
  view: ViewBox
  current: string | null
  focused?: string | null
  onSelect: (id: string) => void
  backdrop?: ReactNode
  terrain: string
  onArtError: () => void
}

function Painting({
  plan,
  current,
  focused,
  onArtError,
}: Pick<Props, 'plan' | 'current' | 'focused' | 'onArtError'>) {
  const mask = useId()
  return (
    <svg className="floor-painting" aria-hidden="true" viewBox={'0 0 ' + SIZE + ' ' + SIZE}>
      {!plan.complete && (
        <defs>
          <mask id={mask} maskUnits="userSpaceOnUse" x="0" y="0" width={SIZE} height={SIZE}>
            {plan.rooms.map((r) => (
              <path
                key={r.room.id}
                d={r.outline}
                fill="white"
                stroke="white"
                strokeWidth="33"
                strokeLinejoin="round"
              />
            ))}
            {plan.doors.map((d, i) => (
              <circle key={i} cx={d.x} cy={d.y} r={d.to ? 68 : 32} fill="white" />
            ))}
          </mask>
        </defs>
      )}
      {plan.rooms.map((r) => (
        <path key={r.room.id} d={r.outline} fill="#302e2a" />
      ))}
      <image
        onError={onArtError}
        href={plan.art}
        width={SIZE}
        height={SIZE}
        mask={plan.complete ? undefined : 'url(#' + mask + ')'}
      />
      {plan.rooms.map(
        ({ room, outline }) =>
          (room.id === current || room.id === focused) && (
            <path
              key={room.id}
              d={outline}
              fill="none"
              stroke={room.id === current ? '#74ebe1' : '#ffcb72'}
              strokeWidth="1.5"
              vectorEffect="non-scaling-stroke"
            />
          ),
      )}
    </svg>
  )
}

export function InteriorMap({ plan, view, current, focused, onSelect, backdrop, terrain, onArtError }: Props) {
  const { step, rooms, doors } = plan
  const active = focused && rooms.some((r) => r.room.id === focused) ? focused : current
  const byId = new Map(rooms.map((r) => [r.room.id, r]))
  const name = (id: string) => byId.get(id)?.room.name || id
  const width = pct(step * 0.76)
  const position = {
    left: (-view.x * 100) / view.w + '%',
    top: (-view.y * 100) / view.h + '%',
    width: (100 * FULL_VB.w) / view.w + '%',
    height: (100 * FULL_VB.h) / view.h + '%',
  }
  return (
    <div className="atlas-paint interior-map" data-across="true" data-ground={terrain}>
      {plan.complete && backdrop}
      <div className="interior-frame">
        {!plan.complete && backdrop && (
          <div className="interior-camera">
            <div className="interior-backdrop" style={position}>
              {backdrop}
            </div>
          </div>
        )}
        {!plan.complete && (
          <ExplorationFog
            sites={rooms}
            radius={step * 0.8}
            contain
            view={{
              x: (view.x * SIZE) / FULL_VB.w,
              y: (view.y * SIZE) / FULL_VB.h,
              w: (view.w * SIZE) / FULL_VB.w,
              h: (view.h * SIZE) / FULL_VB.h,
            }}
          />
        )}
        <div className="interior-camera">
          <div className="interior-board" data-assembled={!plan.art} style={position}>
            {plan.art ? (
              <Painting onArtError={onArtError} plan={plan} current={current} focused={focused} />
            ) : (
              rooms.map(({ room, x, y }) => {
                const tile = floorTile(room)
                const position = ((tile % 4) * 100) / 3 + '% ' + (Math.floor(tile / 4) * 100) / 3 + '%'
                return (
                  <div
                    key={room.id}
                    aria-hidden="true"
                    className="floor-chamber"
                    data-tile={tile}
                    data-current={current === room.id}
                    data-focused={focused === room.id}
                    style={{ ...at(x, y), width, height: width, backgroundPosition: position }}
                  />
                )
              })
            )}
            {doors.map(({ from, to, x, y, vertical }, i) => {
              const dest = from === active ? to : to && to === active ? from : undefined
              const start = byId.get(from)!
              const length = step * 0.33
              const thickness = step * 0.285
              const half = vertical ? (start.y < y ? 'north' : 'south') : start.x < x ? 'west' : 'east'
              return (
                <div key={i}>
                  {!plan.art && (
                    <span
                      className="floor-passage"
                      data-vertical={vertical}
                      data-half={to ? undefined : half}
                      style={{
                        ...at(x, y),
                        width: pct(vertical ? thickness : length),
                        height: pct(vertical ? length : thickness),
                      }}
                    />
                  )}
                  {!to ? (
                    <span
                      className="floor-unknown"
                      role="img"
                      aria-label={'Unexplored exit from ' + name(from)}
                      title="Unexplored exit"
                      style={at(x, y)}
                    >
                      ?
                    </span>
                  ) : (
                    dest && (
                      <button
                        type="button"
                        className="floor-door"
                        style={at(x, y)}
                        title={'Focus ' + name(dest)}
                        aria-label={'Passage to ' + name(dest)}
                        onClick={() => onSelect(dest)}
                      >
                        <span />
                      </button>
                    )
                  )}
                </div>
              )
            })}
            {rooms.map(({ room, x, labelY }) => (
              <button
                key={room.id}
                className="floor-label"
                type="button"
                aria-current={room.id === current ? 'location' : undefined}
                data-focused={room.id === focused}
                title={name(room.id)}
                aria-label={name(room.id)}
                onClick={() => onSelect(room.id)}
                style={{ ...at(x, labelY), width: plan.art ? '23%' : pct(step * 0.76) }}
              >
                <span>{name(room.id)}</span>
              </button>
            ))}
          </div>
        </div>
      </div>
      <div className="floor-key">
        <span>
          <i aria-hidden="true" /> Passage
        </span>
        {doors.some((d) => !d.to) && (
          <span>
            <b aria-hidden="true">?</b> Unexplored
          </span>
        )}
      </div>
    </div>
  )
}
