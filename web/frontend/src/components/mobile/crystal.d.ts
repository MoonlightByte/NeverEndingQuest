export function paintRoll(
  canvas: HTMLCanvasElement,
  pool: { s: number; v: number | string }[],
  progress: number,
  start?: number,
  variant?: number,
): void
export function paintCheck(canvas: HTMLCanvasElement, faces: number[], progress: number, variant?: number): void
export function throwPath(t: number, start: number, target: number, rail: number, variant: number): { x: number; lift: number; spin: number }
