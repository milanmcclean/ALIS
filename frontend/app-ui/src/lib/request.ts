// HTTP errors from the BFF keep the server's words. A 503 that says the model
// capacity is busy is a refusal, not an outage. Network failures have status 0.

export function errorStatus(err: unknown): number | null {
  if (err && typeof err === 'object' && 'status' in err) {
    const status = (err as { status: unknown }).status
    if (typeof status === 'number') return status
  }
  return null
}

function errorMessage(err: unknown): string {
  return err instanceof Error && err.message ? err.message.trim() : ''
}

export function requestErrorMessage(err: unknown, unreachable = 'Could not reach the orchestrator.'): string {
  const status = errorStatus(err)
  const msg = errorMessage(err)
  if (status === 0) return unreachable
  if (msg && status !== null && status >= 400) return msg
  if (err instanceof TypeError) return unreachable
  if (msg) return msg
  return unreachable
}

export function sessionAwareError(err: unknown, fallback: string): string {
  if (errorStatus(err) === 401) return 'Your session has ended. Sign in again.'
  const msg = requestErrorMessage(err, fallback)
  return msg === 'Could not reach the orchestrator.' ? fallback : msg
}
