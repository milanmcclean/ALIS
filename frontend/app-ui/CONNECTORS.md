# Personal connectors — joint UI/BFF contract

Connector records store a workstation address and metadata. Stubs stay
unreadable, config is encrypted, and live probes are limited to the public POST
surface described below.

## Meanings

| Field | Meaning | Live session? |
|---|---|---|
| `type` / `type_id` | One of the offered connector types (`bluebeam`, `revit`, `autocad`, `mcp`) | No |
| `name` | The user's label for this record | No |
| `config.url` | http(s) address of the workstation MCP server | No |
| `config.workstation` or `workstation` | Human name of that workstation | No |
| `config.scopes` or `scopes` | Labels the user keeps with the record. Not enforced as MCP scopes. | No |
| `enabled` | The operator has not turned this record off | No |
| `disabled_by` | Who turned it off (username, or `type withdrawn by …`) | No |
| `status` | Recorded configuration vs a live probe. Readable rows send `"recorded"` | Only `session` |
| `status_detail` | Operator note, or why an unreadable stub cannot be opened | No |
| `last_seen_at` | Stubs send `null`. Reserved for a real probe timestamp | No |

UI labels derived from those fields:

| Label | When |
|---|---|
| **Recorded** | Enabled, config readable, `status` absent or not a live value |
| **Disabled** | `enabled` is false. The user cannot turn it back on |
| **Unreachable** | Enabled, and backend `status` is exactly `unreachable` |
| **Connected** | Enabled, and backend `status` is exactly `session` |
| **Unreadable** | Row exists but config could not be unsealed (vault mismatch / tamper) |

`enabled: true` is never displayed as Connected. `status: "recorded"` is Recorded.
`status: "online"` and any other unknown value are Recorded, not Connected.
Do not probe MCP from the UI. There is no fake connection test.

A connector **record** is stored configuration. A live MCP **session** is a
separate runtime object that is not implemented yet.

## Wire format today

```text
GET  /api/me/connectors
  { connectors: Connector[], types: ConnectorType[] }
  types = approved types only
  Connector.config is decrypted public JSON for the owner
  The BFF projects workstation, scopes, status ("recorded"),
  status_detail, last_seen_at onto the same object
  a tampered/unreadable row is a stub, not JSON null:
    config: null, workstation: null, scopes: [],
    status: "unreadable",
    status_detail: "configuration could not be decrypted; remove and recreate it"
    (invalid JSON uses "configuration is invalid; remove and recreate it")
  older BFFs that still emit JSON null are dropped by the UI

POST /api/me/connectors  { type, name, config }
  201 { connector }
  config is encrypted at rest as v1:<base64 vault blob>, bound to
  user_id + connector-config:{id}
  GET still returns plaintext public config to the owner
  POST 400s if config has secret-looking keys, extra keys, credentials in the
  URL, a fragment, or a literal loopback/link-local/multicast/unspecified address

Legacy plaintext rows migrate on store open: public fields are re-sealed; any
credential-like remainder is stored only as user_secrets name
connector-legacy:{id} and is never returned on GET.

DELETE /api/me/connectors/{id}
  404 to anyone else, as if it does not exist
  also deletes connector:{id} and connector-legacy:{id} secrets
  owner DELETE of an unreadable stub returns 200

GET  /api/admin/connectors
  { connectors, types }  — no config, never secrets

POST /api/admin/connectors/{id}/enabled          { enabled }
POST /api/admin/connector-types/{id}/approved    { enabled }
```

Config the UI sends: `{ url, workstation?, scopes? }` only.
Secret-looking keys are stripped client-side. The BFF also refuses them.

There is no user PATCH. A user cannot re-enable an operator-disabled connector.

Admin listing never includes `config`. Encryption must not change that.
The UI does not change its editor or display if the at-rest encoding changes,
as long as GET still returns decrypted public fields to the owner.

## Unreadable records

The BFF emits the stub the UI asked for. The owner sees **Unreadable**, the
backend `status_detail` when it is public, and Remove. Config, workstation,
and scopes are not rendered. Ciphertext is never copied onto the view.

JSON `null` entries in `connectors[]` are still dropped, for older BFFs.

## Remaining product constraints

1. Keep rejecting secret-looking keys in POST config.
2. Change `status` away from `"recorded"` only when a real probe exists:
   `"recorded" | "unreachable" | "session"`. Never invent `session`.
3. Do not add a user enable route.
4. Do not add an MCP connection-test endpoint for the UI.
5. Failed jobs (including `AdmissionTimeout`: "shared model capacity is busy")
   should persist a user-facing `result.detail` (or reuse `provenance_summary`
   in the BFF) so GET `/api/jobs/{id}/result` does not collapse to "Job failed."
   The UI reads a public reason from `detail`, `provenance_summary`, or
   `result.log` for display, including after reload.

## Encryption vs the UI

At-rest encryption is transparent when unseal succeeds. The UI keeps editing
`url` / workstation / scopes as ordinary fields. Tokens never go in those
fields; they belong in `/me/secrets` if a later protocol needs them.

If unseal fails and a stub row arrives, the UI shows **Unreadable** and still
allows Remove. It does not ask for a password to decrypt. A change of vault
encoding must not require a frontend change as long as GET keeps returning
the public JSON object or this stub.
