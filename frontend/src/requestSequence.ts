/** Monotonic request token. Only the latest token is allowed to commit a response. */
export class RequestSequence {
  private current = 0;

  next(): number {
    this.current += 1;
    return this.current;
  }

  isCurrent(sequence: number): boolean {
    return sequence === this.current;
  }

  invalidate(): void {
    this.current += 1;
  }
}

export function createRequestSequence() {
  return new RequestSequence();
}
