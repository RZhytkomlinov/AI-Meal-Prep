// MSAL configuration built from environment variables.
// See .env.example for what needs to be filled in.

export const msalConfig = {
  auth: {
    clientId: import.meta.env.VITE_AZURE_CLIENT_ID,
    authority: `https://login.microsoftonline.com/${import.meta.env.VITE_AZURE_TENANT_ID}`,
    redirectUri: import.meta.env.VITE_AZURE_REDIRECT_URI || "http://localhost:3000",
  },
  cache: {
    cacheLocation: "sessionStorage",
    storeAuthStateInCookie: false,
  },
};

// Request the custom API scope exposed by the backend app registration.
//
// This has to be the API's own scope, e.g. api://<client-id>/access_as_user.
// Without it MSAL returns a token audienced to something else, the API's
// `audience=entra.client_id` check rejects it, and the user sees a generic
// 401 while the real reason (InvalidAudienceError) is only in the server log.
// Vite inlines the value at build time, so an unset variable is a build-time
// fact and worth saying out loud rather than discovering through a failed
// request.
const apiScope = import.meta.env.VITE_API_SCOPE;

if (!apiScope) {
  console.error(
    "VITE_API_SCOPE is not set. Sign-in will appear to work and every API " +
      "call will come back 401, because the access token will not be " +
      "audienced to this API. Set it in simple_ui/.env - see .env.example.",
  );
}

export const loginRequest = {
  // Filtered rather than passed through: [undefined] is not a scope list MSAL
  // can act on, and an empty array at least fails in a way that names itself.
  scopes: [apiScope].filter(Boolean),
};
