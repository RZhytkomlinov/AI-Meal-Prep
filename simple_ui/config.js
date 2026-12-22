// Where this UI points, and which app registration signs it in.
//
// Written at deploy time, not build time: there is no build. Regenerate it with
//
//   terraform -chdir=terraform/app output -raw ui_config_js > simple_ui/config.js
//
// and for a local API, fill the two ids by hand from `api/.env` (the same
// values ENTRA_CLIENT_ID and ENTRA_TENANT_ID hold). None of this is a secret -
// a client id names an app registration, it does not authenticate as one -
// which is why the file is committed rather than gitignored. It ships with the
// ids blank on purpose: a plausible-looking placeholder id fails with an Entra
// error about the application, which reads like a broken registration, while a
// blank one makes this page say what is actually wrong before it tries.
//
// AZURE_REDIRECT_URI must ALSO be registered as a SPA redirect URI on the
// **AIB2BSaaS Frontend** registration. Terraform holds no Graph permissions,
// so that is a by-hand step, and an unregistered value fails with AADSTS50011 -
// whose message is about redirect URIs and says nothing about which
// registration you are talking to.
window.APP_CONFIG = {
  // The API's origin. No trailing slash; app.js strips one anyway. This
  // default is what `docker compose up` serves.
  API_BASE_URL: "http://localhost:8000",
  // The **UI's** registration (AIB2BSaaS Frontend), which holds the SPA
  // redirect URIs. Not the API's: that one has no redirect URI at all, and
  // asking Entra to sign a browser in as it is AADSTS50011.
  AZURE_CLIENT_ID: "",
  AZURE_TENANT_ID: "",
  // Serve this folder on port 3000 and the registration's existing
  // http://localhost:3000 redirect covers local development unchanged.
  AZURE_REDIRECT_URI: "http://localhost:3000",
  // The **API's** scope, which is what makes the access token audienced to the
  // API: api://<api-client-id>/access_as_user. Without it sign-in succeeds and
  // every call comes back 401, with the real reason (InvalidAudienceError)
  // only in the server's log.
  API_SCOPE: "",
};
