import './Chronicle.css'

export function Chronicle({
  title,
  text,
  failed = false,
  floating = false,
}: {
  title: string
  text: string
  failed?: boolean
  floating?: boolean
}) {
  return (
    <div
      className={floating ? 'chronicle-seal chronicle-floating' : 'chronicle-seal'}
      data-failed={failed}
      role="status"
      aria-live="polite"
    >
      <svg
        aria-hidden="true"
        viewBox="0 0 80 80"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinejoin="round"
      >
        <g className="chronicle-orbit">
          <circle cx="40" cy="40" r="35" strokeOpacity=".4" />
          <circle cx="40" cy="40" r="31" strokeDasharray="1 5.09" />
          {[0, 90, 180, 270].map((angle) => (
            <path
              key={angle}
              transform={'rotate(' + angle + ' 40 40)'}
              d="M40 1L43 5L40 9L37 5Z"
              fill="#fff0bb"
            />
          ))}
        </g>
        <path
          d="M15 38V59Q28 55 40 62Q52 55 65 59V38M40 43Q30 34 19 35V54Q31 53 40 60Q49 53 61 54V35Q50 34 40 43V60"
          fill="#0e2734"
        />
        <path d="M23 41Q30 41 36 45M23 46Q30 46 36 50M57 41Q50 41 44 45M57 46Q50 46 44 50" strokeOpacity=".7" />
        <g className="chronicle-spark" fill="currentColor" stroke="none">
          <path d="M40 11Q42 25 53 26Q42 27 40 40Q38 27 27 26Q38 25 40 11" />
          <path d="M26 23L27 28L31 29L27 30L26 35L25 30L21 29L25 28ZM54 15L55 20L59 21L55 22L54 27L53 22L49 21L53 20Z" />
        </g>
      </svg>
      <div>
        <strong>{title}</strong>
        <span>{text}</span>
      </div>
    </div>
  )
}
