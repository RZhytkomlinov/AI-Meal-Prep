# ADR 0010: The client has no build step, and MSAL is vendored

**Status:** accepted · **Date:** 2026-12-22

## Context

`simple_ui/` was 281 lines of React behind Vite that rendered two states: a
sign-in button, and "You are logged in". So `/agent/*`, the rag routes and the
`PUT /users/...` routes had no caller anywhere - the API's whole surface was
exercised only by its tests.

Replacing it needed a decision about what the client *is*. It exists to prove
the API works and to be demonstrated, not to be a product.

## Decision

Four files - `index.html`, `styles.css`, `app.js`, `config.js` - plus a
vendored copy of `@azure/msal-browser`. No `package.json`, no bundler.

**No build step**, so what is in the folder is what is deployed: the served page
can be read in view-source and compared against the repository, and the deploy
step is an upload rather than a build. The deploy workflow writes `config.js`
from a Terraform output and uploads the folder in one step.

**MSAL is vendored, not loaded from a CDN.** Nobody rebuilds a page that has no
build, and a CDN reference without an integrity hash would let a third party
change the script that holds the access tokens, under a page that otherwise
never changes. `vendor/README.md` names the version and its origin, and
`.gitattributes` keeps the bytes exactly as npm published them.

**`config.js` ships with the ids blank.** A plausible-looking placeholder fails
with an Entra error about the application, which reads like a broken
registration; a blank one makes the page say what is actually missing before it
tries to sign in.

## Consequences

- The page downscales an image to 2048px on the long edge before uploading,
  because the browser is the only place that can be done: F0 Document
  Intelligence refuses a file over 4 MB and a phone photo is routinely 3-8. It
  touches only what a canvas can decode - a PDF re-encoded as an image would
  lose its text layer, and a HEIC the browser cannot decode is sent as-is and
  may still be refused, which is the honest outcome.
- Every key `app.js` reads off `window.APP_CONFIG` must appear in the
  `ui_config_js` Terraform output and nothing else should; the two sides have to
  be compared when either changes. The predecessor output emitted a variable
  nothing read while omitting two the UI required.
- A header the page needs must be in `expose_headers` on `CORSMiddleware`.
  `fetch` exposes only the safelisted response headers, so without it the UI
  reads `null` for both `Retry-After` and the request id - and it cannot be
  caught locally, where the two are usually the same origin.
- `AZURE_REDIRECT_URI` must be registered as a SPA redirect URI by hand.
  Terraform holds no Graph permissions, and an unregistered one fails with
  AADSTS50011, whose message is about redirect URIs and says nothing about
  client ids.

## Alternatives

- **Keep React/Vite.** A build step, a lockfile and a bundle to audit, for a
  page with five screens and no state to speak of.
- **MSAL from a CDN.** One less vendored file, and an unpinned third party
  inside the token path.
