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
// This should be configured in the frontend .env as VITE_API_SCOPE.
export const loginRequest = {
  scopes: [import.meta.env.VITE_API_SCOPE],
};
