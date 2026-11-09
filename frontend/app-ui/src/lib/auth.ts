// Sign-in copy: a wrong password and an unknown name must fail the same way.

function errorMessage(err: unknown): string | null {
  return err instanceof Error && err.message ? err.message : null
}

export function signInErrorMessage(err: unknown): string {
  const msg = errorMessage(err)
  if (msg && /attempts/i.test(msg)) return msg
  return 'Those credentials were not recognised.'
}

export function registerErrorMessage(err: unknown): string {
  return errorMessage(err) ?? 'Could not create the account.'
}
