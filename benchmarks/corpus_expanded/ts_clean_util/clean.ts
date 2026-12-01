export function clamp(value: number, low: number, high: number): number {
  if (Number.isNaN(value)) {
    throw new TypeError("value must be a number");
  }
  return Math.min(high, Math.max(low, value));
}

export function formatId(id: string): string {
  return id.trim().toUpperCase();
}
