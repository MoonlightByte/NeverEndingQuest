import { useId, useState } from 'react'
import mist from '../../assets/atlas/fog.webp'
import type { Site } from './atlasGeometry'
import type { ViewBox } from './useMapPanZoom'

const texture = { href: mist, width: '100%', height: '100%', preserveAspectRatio: 'xMidYMid slice' }

interface Props {
  sites: (Site & { radius?: number })[]
  roads?: { key: string; line: string }[]
  hidden?: { x: number; y: number }[]
  radius: number
  view: ViewBox
  contain?: boolean
}

// The texture fills the window, but its openings live in map coordinates. A
// second SVG viewport keeps these projections independent, including when
// the board is letterboxed. Only discovered sites and roads open the mask.
export function ExplorationFog({ sites, roads, hidden, radius, view, contain }: Props) {
  const id = useId()
  const brush = 'url(#' + id + '-brush)'
  // Don't replay discoveries on reopening the map or switching views.
  const [initialSites] = useState(() => new Set(sites.map(({ room }) => room.id)))
  const [initialRoads] = useState(() => new Set(roads?.map(({ key }) => key)))
  return (
    <svg className="atlas-fog" aria-hidden="true" width="100%" height="100%">
      <defs>
        <radialGradient id={id + '-brush'}>
          <stop offset="42%" />
          <stop offset="63%" stopOpacity=".85" />
          <stop offset="84%" stopOpacity=".24" />
          <stop offset="100%" stopOpacity="0" />
        </radialGradient>
        <radialGradient id={id + '-veil'}>
          <stop offset="35%" stopColor="white" />
          <stop offset="100%" stopColor="white" stopOpacity="0" />
        </radialGradient>
        {/* A soft, asymmetric clearing. Vary the bearing without any random
            state so revisiting, resizing and refreshing all agree. */}
        <g id={id + '-clearing'} fill={brush}>
          <circle r="0.92" />
          <circle cx="0.36" cy="-0.21" r="0.63" />
          <circle cx="-0.24" cy="0.4" r="0.57" />
          <circle cx="-0.4" cy="-0.25" r="0.51" />
        </g>
        <filter id={id + '-blur'} filterUnits="userSpaceOnUse" x="0" y="0" width="1200" height="900">
          <feGaussianBlur stdDeviation={radius * 0.14} />
        </filter>
        <mask id={id} x="0" y="0" width="100%" height="100%" maskUnits="userSpaceOnUse">
          <rect width="100%" height="100%" fill="white" />
          <svg
            width="100%"
            height="100%"
            overflow="visible"
            viewBox={[view.x, view.y, view.w, view.h].join(' ')}
            preserveAspectRatio={contain ? 'xMidYMid meet' : 'none'}
          >
            {roads && roads.length > 0 && (
              <g
                fill="none"
                stroke="black"
                strokeWidth={radius * 0.69}
                strokeLinecap="round"
                filter={'url(#' + id + '-blur)'}
              >
                {roads.map(({ key, line }) => (
                  <path key={key} d={line} className="fog-route" data-new={!initialRoads.has(key)} />
                ))}
              </g>
            )}
            {/* A long road can pass across a third, undiscovered site. Its
                ink stays legible above the fog, but its clearing stops here. */}
            {!!roads?.length &&
              hidden?.map(({ x, y }) => (
                <circle key={x + ',' + y} cx={x} cy={y} r={radius * 0.55} fill={'url(#' + id + '-veil)'} />
              ))}
            {sites.map(({ room, x, y, radius: reach = radius }) => (
              <use
                key={room.id}
                href={'#' + id + '-clearing'}
                className="fog-clearing"
                data-new={!initialSites.has(room.id)}
                transform={`translate(${x} ${y}) scale(${reach}) rotate(${Math.round(x + y) % 360})`}
              />
            ))}
          </svg>
        </mask>
      </defs>
      <g mask={'url(#' + id + ')'}>
        {/* Keep the unknown opaque even before the illustration loads or if it fails. */}
        <rect width="100%" height="100%" fill="#061923" />
        {/* Only the mist moves. The solid backing and discovery mask stay
            fixed, even when the two passing banks fade through each other. */}
        <g className="atlas-fog-mist">
          <image {...texture} />
          <image {...texture} className="atlas-fog-bank" />
          <image {...texture} className="atlas-fog-bank atlas-fog-near" />
        </g>
      </g>
    </svg>
  )
}
