# simple_ui

The working client for the API: sign in, record allergies, upload a recipe
(a photo included), search, and run the planner through both of its
human-in-the-loop stops.

Four files and a vendored library. **No build step, no `package.json`, no
framework** - what is in this folder is what gets deployed, which is also why
the deployed page can be read in a browser's view-source and compared with the
repository.

```
index.html   the markup, one section per thing the API does
styles.css   moderate CSS - one column, system fonts
app.js       MSAL sign-in, the API calls, the browser-side photo downscale
config.js    where it points; regenerated at deploy time, committed blank
vendor/      @azure/msal-browser, pinned and committed (see vendor/README.md)
```

## Running it

```bash
cd simple_ui
python -m http.server 3000
```

Then open **http://localhost:3000**, not `http://127.0.0.1:3000`. The port
matters because `http://localhost:3000` is already registered as a SPA redirect
URI on the **AIB2BSaaS Frontend** app registration, so local development needs
nothing added by hand; the spelling matters because the two are different
origins to both Entra and CORS, and `127.0.0.1` is in neither the registration
nor the API's default `cors_origins`. Opening `index.html` as a `file://` URL
does not work at all - MSAL needs an origin.

Then fill `config.js`:

- `AZURE_CLIENT_ID` - the **UI's** registration (`AIB2BSaaS Frontend`), the one
  that holds the redirect URIs. Not the API's, which holds none; asking Entra
  to sign a browser in as the API registration is `AADSTS50011`, whose message
  talks about redirect URIs and never mentions client ids.
- `AZURE_TENANT_ID` and `API_SCOPE` - the same values `api/.env` holds as
  `ENTRA_TENANT_ID` and `api://<ENTRA_CLIENT_ID>/access_as_user`. A wrong
  scope signs in cleanly and then 401s every call, with the real reason
  (`InvalidAudienceError`) only in the server's log.

The page refuses to start and says which key is missing rather than failing at
the first request, because that failure is otherwise indistinguishable from a
broken deployment.

For the deployed API, regenerate the whole file:

```bash
terraform -chdir=terraform/app output -raw ui_config_js > simple_ui/config.js
```

and add that `AZURE_REDIRECT_URI` to the frontend registration's SPA redirect
URIs by hand - Terraform holds no Graph permissions.

## What is worth knowing about `app.js`

- **Photos are downscaled to 2048px before upload.** F0 Document Intelligence
  refuses a file over 4 MB and a phone photo is routinely 3-8, so the API
  rejects those at upload rather than accepting a file certain to fail in the
  worker. The browser does it; nothing server-side re-encodes. A HEIC the
  browser cannot decode is sent as-is, which is honest - this cannot fix what
  it cannot read.
- **A token is fetched per request**, from MSAL's cache, rather than held in a
  variable. There is no copy of an access token in this page's own state.
- **Errors name the request and quote the server.** This page is also the
  diagnostic tool for the deployment: 401 is the audience, 403 a role, 429 the
  rate limit, 503 a dependency - and guessing between them from a blank screen
  is what made the first deploy take a day. A failed `fetch` says to check
  `CORS_ORIGINS` and `/health/ready`, because that is what it usually is.
- **One session id per page load**, so a reload starts a new conversation
  rather than resuming a checkpointed run whose pending interrupt this page no
  longer knows about.
