# MSAL / Entra ID SSO Frontend

A minimal React app (Vite) with a login page and a "you are logged in" screen,
authenticating against Microsoft Entra ID via `@azure/msal-browser` / `@azure/msal-react`.

## 1. What you need from Azure (Entra ID)

Register an app in **Entra ID > App registrations > New registration**, then collect:

| Value | Where to find it |
|---|---|
| **Application (client) ID** | App registration > Overview |
| **Directory (tenant) ID** | App registration > Overview |
| **Redirect URI** | App registration > Authentication > "Single-page application" platform > Redirect URIs. Add `http://localhost:3000` for local dev, plus your production URL later. |

When adding the redirect URI, choose platform type **Single-page application (SPA)** — not "Web" — so MSAL's browser-based auth flow (with PKCE) works correctly.

Under **App registration > API permissions**, `User.Read` (Microsoft Graph, delegated) is usually added by default — that's enough for basic sign-in. Add more scopes there if your backend needs to call Graph or a custom API on the user's behalf.

If your backend also needs to validate tokens itself, you'll separately need the tenant ID and client ID there too (and possibly to expose a custom API scope under "Expose an API" if the frontend should call your backend with an access token).

## 2. Setup

```bash
npm install
cp .env.example .env
```

Fill in `.env`:

```
VITE_AZURE_CLIENT_ID=<application client id>
VITE_AZURE_TENANT_ID=<directory tenant id>
VITE_AZURE_REDIRECT_URI=http://localhost:3000
```

## 3. Run

```bash
npm run dev
```

Open http://localhost:3000. Click "Sign in with Microsoft" — a popup will handle the Entra ID login. On success you'll see "You are logged in".

## 4. Backend call on fresh sign-in

On sign-in, the app checks `sessionStorage` for an existing MSAL session (keys prefixed `msal.`). If there isn't one — i.e. this is a fresh login, not a page-refresh with an existing session — it silently acquires an access token and calls:

```
GET http://localhost:8000/auth
Authorization: Bearer <access token>
```

The response is read as **plain text** (`res.text()`) and shown on the page under "You are logged in". Change `BACKEND_AUTH_URL` in `src/App.jsx` if your backend runs elsewhere, and make sure it validates the token as described earlier in this conversation (audience = your API's client ID, issued by your tenant) and has CORS enabled for `http://localhost:3000`.

## 5. Notes

- Uses `loginPopup` (no redirect page needed) — simplest for a single-page app.
- Session persists via `sessionStorage` (clears when the browser tab closes). Change `cacheLocation` to `localStorage` in `src/authConfig.js` if you want it to persist across tabs/sessions.
- To call your backend with the user's identity, use `instance.acquireTokenSilent(...)` to get an access token and send it as a `Bearer` token — your backend then validates it against the same tenant ID / client ID (or an exposed API scope).
- For production, add your deployed URL as an additional SPA redirect URI in the Entra ID app registration.
