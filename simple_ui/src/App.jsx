import { useState } from "react";
import { useMsal, AuthenticatedTemplate, UnauthenticatedTemplate } from "@azure/msal-react";
import { InteractionStatus } from "@azure/msal-browser";
import { loginRequest } from "./authConfig";

// The API's origin, from the build-time environment. Vite inlines this, so
// the UI must be rebuilt when the API moves - which is why
// `terraform output -raw ui_env_fragment` writes it rather than the app
// discovering it at runtime. The fallback is the local docker-compose API;
// deployed, a missing value would send every call to the visitor's own
// machine, and from an HTTPS origin the browser blocks that as mixed content
// before it is even sent.
const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL || "http://localhost:8000"
).replace(/\/+$/, "");

const BACKEND_AUTH_URL = `${API_BASE_URL}/auth/me`;

// MSAL (with cacheLocation: "sessionStorage") writes its cache entries
// with a "msal." prefix. If none exist yet, there's no prior session.
function hasExistingMsalSession() {
  return Object.keys(sessionStorage).some((key) => key.startsWith("msal."));
}

export default function App() {
  const { instance, inProgress } = useMsal();
  const [backendMessage, setBackendMessage] = useState("");
  const [backendLoading, setBackendLoading] = useState(false);
  const [backendError, setBackendError] = useState("");

  const callBackendAuth = async () => {
    setBackendLoading(true);
    setBackendError("");
    try {
      const account = instance.getActiveAccount();
      const tokenResponse = await instance.acquireTokenSilent({
        ...loginRequest,
        account,
      });

      const res = await fetch(BACKEND_AUTH_URL, {
        headers: {
          Authorization: `Bearer ${tokenResponse.accessToken}`,
        },
      });

      if (!res.ok) {
        throw new Error(`Backend responded with ${res.status}`);
      }

      const user = await res.json();
      const who = user.display_name || user.username || user.email || user.sub;
      setBackendMessage(
        `Signed in as ${who} (user #${user.id}), ` +
          `${user.allergies?.length ?? 0} allergies on file.`,
      );
    } catch (error) {
      console.error(error);
      setBackendError("Could not reach the backend.");
    } finally {
      setBackendLoading(false);
    }
  };

  const handleLogin = async () => {
    const alreadyHadSession = hasExistingMsalSession();
    try {
      await instance.loginPopup(loginRequest);
      // Only hit the backend if there was no existing session before this login.
      if (!alreadyHadSession) {
        await callBackendAuth();
      }
    } catch (error) {
      console.error(error);
    }
  };

  const handleLogout = () => {
    setBackendMessage("");
    setBackendError("");
    instance.logoutPopup();
  };

  return (
    <div className="page">
      <div className="card">
        <UnauthenticatedTemplate>
          <h1>Sign in</h1>
          <p>Use your organization account to continue.</p>
          <button
            className="btn"
            onClick={handleLogin}
            disabled={inProgress !== InteractionStatus.None}
          >
            {inProgress !== InteractionStatus.None ? "Signing in..." : "Sign in with Microsoft"}
          </button>
        </UnauthenticatedTemplate>

        <AuthenticatedTemplate>
          <h1>You are logged in</h1>

          {backendLoading && <p>Contacting backend...</p>}
          {backendError && <p className="error">{backendError}</p>}
          {backendMessage && <p className="backend-message">{backendMessage}</p>}

          <button className="btn btn-secondary" onClick={handleLogout}>
            Sign out
          </button>
        </AuthenticatedTemplate>
      </div>
    </div>
  );
}
