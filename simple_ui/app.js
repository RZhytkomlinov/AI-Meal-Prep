/*
 * The UI, in one file.
 *
 * It exists to exercise the API end to end - sign in, record allergies, upload
 * a recipe (including a photo, which is read by Document Intelligence), search,
 * and run the agent through its two human-in-the-loop stops. It is deliberately
 * plain: no framework, no build step, no package.json, so what is deployed is
 * what is in the repository and a cold reader can follow it top to bottom.
 *
 * Three things in here are not incidental.
 *
 * **Images are downscaled in the browser before upload.** F0 Document
 * Intelligence refuses a file over 4 MB and a phone photo is routinely 3-8, so
 * the API rejects those at upload rather than accepting a file certain to fail
 * in the worker. Downscaling to 2048px on the long edge turns a refusal into a
 * successful read, and 2048 is comfortably more than `prebuilt-read` needs for
 * printed text.
 *
 * **A token is fetched per request, not held.** `acquireTokenSilent` reads
 * MSAL's cache and refreshes when it must, so there is no copy of the access
 * token in this module's own state to go stale or leak into a log.
 *
 * **Every error path says which request failed and what the server said.** This
 * page is also the diagnostic tool for the deployment: a 401 means the audience
 * is wrong, a 403 a missing role, a 429 the rate limit, a 503 a dependency
 * being down - and guessing between them from a blank screen is what made the
 * first deploy take a day.
 */

const CONFIG = window.APP_CONFIG || {};
const API = String(CONFIG.API_BASE_URL || "").replace(/\/+$/, "");

// The long edge an uploaded photo is reduced to. Chosen against the service,
// not the screen: F0 refuses over 4 MB, and 2048px of printed recipe is more
// resolution than `prebuilt-read` needs.
const MAX_IMAGE_EDGE = 2048;
const IMAGE_QUALITY = 0.85;

// How long to keep polling an upload. OCR genuinely takes tens of seconds, so
// this is generous; `ocr` is reported as its own status so the page can say
// "reading your photo" rather than leaving a spinner to imply a hang.
const POLL_INTERVAL_MS = 2000;
const POLL_TIMEOUT_MS = 180000;

const TERMINAL_STATUSES = new Set(["indexed", "failed", "empty"]);

// One session id per page load. The agent's checkpointer keys the thread on
// it, so a reload starts a new conversation rather than resuming one whose
// pending interrupt this page no longer knows about.
const SESSION_ID = `ui-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;

const $ = (id) => document.getElementById(id);

/* -- configuration ---------------------------------------------------- */

function configProblem() {
  const missing = ["API_BASE_URL", "AZURE_CLIENT_ID", "AZURE_TENANT_ID", "API_SCOPE"].filter(
    (key) => !CONFIG[key],
  );
  if (missing.length) {
    return (
      `config.js is missing ${missing.join(", ")}. Fill it in, or regenerate ` +
      `it with: terraform -chdir=terraform/app output -raw ui_config_js`
    );
  }
  if (!String(CONFIG.API_SCOPE).includes("/")) {
    return (
      `API_SCOPE should look like api://<api-client-id>/access_as_user; ` +
      `"${CONFIG.API_SCOPE}" will sign in and then 401 on every call.`
    );
  }
  return "";
}

/* -- auth -------------------------------------------------------------- */

let msalApp = null;
let account = null;

async function initAuth() {
  msalApp = new msal.PublicClientApplication({
    auth: {
      clientId: CONFIG.AZURE_CLIENT_ID,
      authority: `https://login.microsoftonline.com/${CONFIG.AZURE_TENANT_ID}`,
      redirectUri: CONFIG.AZURE_REDIRECT_URI || window.location.origin,
    },
    cache: { cacheLocation: "sessionStorage" },
  });
  // Required since MSAL v3, and skipping it fails later with something that
  // does not mention initialisation.
  await msalApp.initialize();

  // Completes a redirect sign-in. Returns null on an ordinary page load.
  const result = await msalApp.handleRedirectPromise();
  if (result?.account) {
    account = result.account;
  } else {
    account = msalApp.getAllAccounts()[0] || null;
  }
  if (account) {
    msalApp.setActiveAccount(account);
  }
}

async function accessToken() {
  if (!account) {
    throw new Error("Not signed in");
  }
  const request = { scopes: [CONFIG.API_SCOPE], account };
  try {
    const result = await msalApp.acquireTokenSilent(request);
    return result.accessToken;
  } catch (error) {
    if (error instanceof msal.InteractionRequiredAuthError) {
      // Consent, MFA or an expired refresh token: the user has to be asked.
      // `acquireTokenRedirect` resolves once it has *started* the navigation,
      // and the browser does not abandon the current task to leave the page -
      // so returning an empty string here races, and the caller can get as far
      // as sending `Authorization: Bearer ` and showing the 401's advice about
      // a misconfigured scope for what is an ordinary consent prompt.
      msalApp.acquireTokenRedirect(request);
      throw new Error("Signing you in again - this page is about to redirect.");
    }
    throw error;
  }
}

/* -- the API ----------------------------------------------------------- */

/** Fetch with a bearer token, and an error that names what went wrong. */
async function api(path, { method = "GET", json, body, headers = {} } = {}) {
  const token = await accessToken();
  const init = { method, headers: { Authorization: `Bearer ${token}`, ...headers } };
  if (json !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(json);
  } else if (body !== undefined) {
    init.body = body;
  }

  let response;
  try {
    response = await fetch(`${API}${path}`, init);
  } catch (error) {
    // A network-level failure, which on a deployed page is usually CORS or a
    // replica that is out of the load balancer - neither of which says so.
    throw new Error(
      `${method} ${path} could not be reached (${error.message}). If the API is ` +
        `deployed, check CORS_ORIGINS includes ${window.location.origin}, and ` +
        `that /health/ready is 200.`,
    );
  }

  if (response.status === 204) {
    return null;
  }

  const text = await response.text();
  let payload = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = null;
    }
  }

  if (!response.ok) {
    const detail = payload?.detail ?? text.slice(0, 300) ?? "";
    const requestId = response.headers.get("x-request-id");
    const hint = {
      401: " (the token is not audienced to this API - check API_SCOPE)",
      403: " (authenticated, but not allowed)",
      413: " (too large)",
      415: " (unsupported file type)",
      429: ` (rate limited; retry after ${response.headers.get("retry-after")}s)`,
      503: " (a dependency is unavailable - see /health/ready)",
    }[response.status];
    throw new Error(
      `${method} ${path} -> ${response.status}${hint || ""}: ${
        typeof detail === "string" ? detail : JSON.stringify(detail)
      }${requestId ? ` [request ${requestId}]` : ""}`,
    );
  }
  return payload;
}

/* -- small helpers ----------------------------------------------------- */

function setStatus(id, message, kind = "") {
  const node = $(id);
  node.textContent = message;
  node.className = `status ${kind}`;
}

function text(value) {
  return value === null || value === undefined || value === "" ? "-" : String(value);
}

/** "400 g" from {quantity: 400, unit: "g"} - a number with no unit is a trap. */
function quantityLine(entry) {
  if (typeof entry === "string") {
    return entry;
  }
  return [entry.quantity, entry.unit, entry.name].filter((part) => part || part === 0).join(" ");
}

/**
 * Rows for a grocery list: [name, quantity, unit, the original item].
 *
 * The server's shape is `GroceryList` - `{items: [{name, quantity, unit,
 * estimated_price, used_in}], already_in_pantry, estimated_total}` - and the
 * item is carried through rather than flattened away, because an edit has to
 * be sent back in that same shape. Quantity and unit stay in separate columns
 * for the same reason, and because "2" on its own means two grams as readily
 * as two kilograms.
 */
function groceryRows(list) {
  const items = Array.isArray(list?.items) ? list.items : [];
  return items.map((entry) =>
    typeof entry === "object"
      ? [text(entry.name), entry.quantity ?? "", text(entry.unit), entry]
      : [String(entry), "", "-", { name: String(entry) }],
  );
}

/**
 * Name, quantity, unit - one row per grocery item.
 *
 * When `editable`, only the quantity is an input, and the row's whole original
 * item is stashed on it. That is what lets an edit be sent back as a
 * `GroceryList` rather than as a flat `{name: "500"}` dictionary: the server
 * saves an edited list **as the user left it**, so a flattened one would be
 * what every later reader of that state gets, units, pantry list and total
 * included.
 */
function fillTable(tbodyId, rows, { editable = false } = {}) {
  const tbody = $(tbodyId);
  tbody.replaceChildren();
  for (const [name, quantity, unit, item] of rows) {
    const tr = document.createElement("tr");
    const nameCell = document.createElement("td");
    nameCell.textContent = name;

    const quantityCell = document.createElement("td");
    const shown = quantity === "" || quantity === null || quantity === undefined
      ? ""
      : String(quantity);
    if (editable) {
      const input = document.createElement("input");
      input.type = "text";
      input.inputMode = "decimal";
      // Both, and not just `.value`: assigning the property leaves
      // `defaultValue` as the empty attribute, so "has the user changed this?"
      // would answer yes for every row and send an "edit" decision for a list
      // nobody touched.
      input.value = shown;
      input.defaultValue = shown;
      input.dataset.item = JSON.stringify(item);
      quantityCell.appendChild(input);
    } else {
      quantityCell.textContent = shown || "-";
    }

    const unitCell = document.createElement("td");
    unitCell.textContent = unit;

    tr.append(nameCell, quantityCell, unitCell);
    tbody.appendChild(tr);
  }
}

/* -- allergies --------------------------------------------------------- */

function renderAllergies(user) {
  const labels = (user.allergies || []).map((a) => a.label);
  $("allergies-input").value = labels.join("\n");
  $("who").textContent = `${user.display_name || user.username || user.email || user.sub}`;
}

async function loadMe() {
  const user = await api("/auth/me");
  renderAllergies(user);
  return user;
}

async function saveAllergies(event) {
  event.preventDefault();
  const labels = $("allergies-input")
    .value.split(/[\n,]/)
    .map((value) => value.trim())
    .filter(Boolean);
  setStatus("allergies-status", "Saving...");
  try {
    const user = await api("/users/me/allergies", {
      method: "PUT",
      json: labels.map((label) => ({ label, severity: "avoid" })),
    });
    renderAllergies(user);
    setStatus(
      "allergies-status",
      labels.length
        ? `Saved: ${labels.join(", ")}. Every plan is now checked against these in code.`
        : "Saved: no allergies recorded.",
      "ok",
    );
  } catch (error) {
    setStatus("allergies-status", error.message, "error");
  }
}

/* -- uploads ----------------------------------------------------------- */

// Anything the browser calls an image. Not a list of formats: `createImageBitmap`
// below already answers "can I decode this", and a hand-kept list only gets it
// wrong - BMP and TIFF are in this page's own file input and Chrome decodes
// BMP perfectly well, so naming jpeg/png/webp meant a 9 MB bitmap went up
// undownscaled and came back a 413 for no reason.
const IMAGE_TYPES = /^image\//;

/**
 * Shrink a photo in the browser so F0 Document Intelligence will accept it.
 *
 * Returns the original file untouched for anything the browser cannot decode -
 * a PDF, a .docx, a HEIC on a browser without the codec - because the point is
 * to make a photo smaller, not to re-encode a document: a PDF turned into an
 * image loses its text layer and starts costing OCR pages it never needed. A
 * file that fails to decode is sent as it is and may still be refused, which
 * is the honest outcome: this cannot fix what it cannot read.
 */
async function downscaleImage(file) {
  if (!IMAGE_TYPES.test(file.type)) {
    return file;
  }
  let bitmap;
  try {
    bitmap = await createImageBitmap(file);
  } catch {
    return file;
  }
  const longest = Math.max(bitmap.width, bitmap.height);
  if (longest <= MAX_IMAGE_EDGE && file.size <= 3.5 * 1024 * 1024) {
    bitmap.close?.();
    return file;
  }
  const scale = Math.min(1, MAX_IMAGE_EDGE / longest);
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(bitmap.width * scale);
  canvas.height = Math.round(bitmap.height * scale);
  canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close?.();

  const blob = await new Promise((resolve) =>
    canvas.toBlob(resolve, "image/jpeg", IMAGE_QUALITY),
  );
  if (!blob || blob.size >= file.size) {
    // Re-encoding made it bigger, which happens with an already-optimised
    // image. Send what the user picked.
    return file;
  }
  const name = file.name.replace(/\.[^.]+$/, "") + ".jpg";
  return new File([blob], name, { type: "image/jpeg" });
}

async function listDocuments() {
  const documents = await api("/recipes?limit=50");
  const tbody = $("documents-body");
  tbody.replaceChildren();
  $("documents-empty").hidden = documents.length > 0;
  $("documents").hidden = documents.length === 0;

  for (const document_ of documents) {
    const tr = document.createElement("tr");
    const cells = [
      document_.filename,
      document_.status,
      text(document_.title),
      String(document_.recipe_count),
      String(document_.chunk_count),
      document_.ocr_pages
        ? `${document_.ocr_pages} page(s)` +
          (document_.ocr_confidence ? ` @ ${document_.ocr_confidence.toFixed(2)}` : "")
        : "-",
    ];
    for (const value of cells) {
      const td = document.createElement("td");
      td.textContent = value;
      tr.appendChild(td);
    }
    if (document_.status === "failed" && document_.error) {
      tr.title = document_.error;
    }

    const actions = document.createElement("td");
    if (TERMINAL_STATUSES.has(document_.status) && document_.status !== "indexed") {
      const retry = document.createElement("button");
      retry.type = "button";
      retry.textContent = "Retry";
      retry.onclick = () => withUploadStatus(() => retryDocument(document_.id));
      actions.appendChild(retry);
    }
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "Delete";
    remove.onclick = () => withUploadStatus(() => deleteDocument(document_.id));
    actions.appendChild(remove);
    tr.appendChild(actions);

    tbody.appendChild(tr);
  }
}

async function withUploadStatus(action) {
  try {
    await action();
  } catch (error) {
    setStatus("upload-status", error.message, "error");
  }
}

async function retryDocument(id) {
  stopPolling();
  await api(`/recipes/${encodeURIComponent(id)}/retry`, { method: "POST" });
  setStatus("upload-status", "Queued again.", "ok");
  await pollDocument(id);
}

async function deleteDocument(id) {
  await api(`/recipes/${encodeURIComponent(id)}`, { method: "DELETE" });
  setStatus("upload-status", "Deleted, with its chunks and any cached transcription.", "ok");
  await listDocuments();
}

// The document currently being polled. One poller at a time: a second upload,
// or Retry while the first is still going, would otherwise run two loops that
// both write this page's one status line - and double the request rate, which
// at two requests a tick is already 60 a minute against an allowance of 120.
let pollingId = null;

/**
 * Poll one document until it reaches a terminal status.
 *
 * The table is refreshed only when the status actually changes, not on every
 * tick. That halves the request rate, and the per-document GET is what says
 * when there is anything new to show anyway.
 */
async function pollDocument(id) {
  pollingId = id;
  const started = Date.now();
  let lastStatus = null;
  while (Date.now() - started < POLL_TIMEOUT_MS) {
    if (pollingId !== id) {
      // Something else took over - a newer upload, or a retry. Stop quietly
      // rather than fighting it for the status line.
      return null;
    }
    const document_ = await api(`/recipes/${encodeURIComponent(id)}`);
    if (document_.status !== lastStatus) {
      lastStatus = document_.status;
      await listDocuments();
    }
    if (TERMINAL_STATUSES.has(document_.status)) {
      if (document_.status === "indexed") {
        const how = document_.ocr_pages
          ? `read ${document_.ocr_pages} page(s) with Document Intelligence`
          : "parsed directly - no OCR needed";
        setStatus(
          "upload-status",
          `Indexed: ${document_.recipe_count} recipe(s), ` +
            `${document_.chunk_count} chunk(s), ${how}.`,
          "ok",
        );
      } else {
        setStatus(
          "upload-status",
          `${document_.status}: ${text(document_.error)}`,
          "error",
        );
      }
      pollingId = null;
      return document_;
    }
    setStatus(
      "upload-status",
      document_.status === "ocr"
        ? "Reading your photo with Document Intelligence - this takes a few seconds..."
        : `Status: ${document_.status}...`,
    );
    await new Promise((resolve) => setTimeout(resolve, POLL_INTERVAL_MS));
  }
  setStatus("upload-status", "Still not finished; the worker may not be running.", "error");
  return null;
}

/** Stop whatever is being polled, so a new upload owns the status line. */
function stopPolling() {
  pollingId = null;
}

async function upload(event) {
  event.preventDefault();
  const input = $("upload-input");
  const chosen = input.files?.[0];
  if (!chosen) {
    return;
  }
  // The gap between this click and the 202 covers a downscale, a
  // multi-megabyte POST and the server storing a blob - seconds on a phone,
  // during which the button looks like it did nothing. A second click is two
  // blobs, two queue messages and, for a photo, two pages of a monthly
  // allowance of about 500. `#agent-run` and `#approve` already do this.
  const button = $("upload-submit");
  button.disabled = true;
  stopPolling();
  setStatus("upload-status", "Preparing...");
  try {
    const file = await downscaleImage(chosen);
    if (file !== chosen) {
      setStatus(
        "upload-status",
        `Downscaled from ${(chosen.size / 1048576).toFixed(1)} MB to ` +
          `${(file.size / 1048576).toFixed(1)} MB so the free OCR tier will take it. Uploading...`,
      );
    } else {
      setStatus("upload-status", "Uploading...");
    }

    const form = new FormData();
    form.append("file", file, file.name);
    form.append("visibility", $("upload-public").checked ? "public" : "private");
    const accepted = await api("/recipes/upload", { method: "POST", body: form });
    input.value = "";
    // Re-enabled before the poll, not after it: the upload is done, and the
    // next one is allowed to interrupt this one's progress reporting.
    button.disabled = false;
    await pollDocument(accepted.document.id);
  } catch (error) {
    setStatus("upload-status", error.message, "error");
  } finally {
    button.disabled = false;
  }
}

/* -- search ------------------------------------------------------------ */

async function search(event) {
  event.preventDefault();
  const query = $("search-input").value.trim();
  if (!query) {
    return;
  }
  setStatus("search-status", "Searching...");
  $("search-results").replaceChildren();
  try {
    const response = await api("/recipes/search", {
      method: "POST",
      json: { query, top_k: 5, include_public: $("search-public").checked },
    });
    setStatus(
      "search-status",
      `${response.count} result(s)` +
        (response.used_semantic_ranker ? ", semantically reranked" : "") +
        ". Your allergies were excluded by the server.",
      "ok",
    );
    const list = $("search-results");
    for (const hit of response.results) {
      const li = document.createElement("li");
      const title = document.createElement("strong");
      title.textContent = hit.title;
      const meta = document.createElement("p");
      meta.className = "note";
      meta.textContent =
        `${hit.section} · score ${hit.score.toFixed(3)}` +
        (hit.cuisine ? ` · ${hit.cuisine}` : "") +
        (hit.prep_minutes ? ` · ${hit.prep_minutes} min` : "") +
        (hit.allergens.length ? ` · contains ${hit.allergens.join(", ")}` : "");
      const body = document.createElement("p");
      body.textContent = hit.content;
      li.append(title, meta, body);
      list.appendChild(li);
    }
  } catch (error) {
    setStatus("search-status", error.message, "error");
  }
}

/* -- the agent --------------------------------------------------------- */

// The grocery list the run is currently suspended on. Held because an edit has
// to be sent back whole, and the fields the user cannot edit have to survive
// the round trip.
let pendingGroceryList = null;

function resetAgentPanels() {
  for (const id of ["clarify", "review", "plan", "blocked"]) {
    $(id).hidden = true;
  }
}

// The slots a `DayPlan` carries, in the order they are eaten. A day holds
// `breakfast`, `lunch` and `dinner` as three nullable objects - there is **no**
// `meals` array in the JSON. `WeekPlan.all_meals()` and `DayPlan.meals()` are
// Python methods on the server's own model and never cross the wire, which is
// exactly the kind of thing a client can get wrong without erroring: reading
// `day.meals` yields `undefined`, renders an empty list under every heading,
// and looks like the model returned nothing.
const MEAL_SLOTS = ["breakfast", "lunch", "dinner"];

/** One meal as "Spaghetti carbonara - 25 min", with its ingredients under it. */
function mealItem(slot, meal) {
  const li = document.createElement("li");
  const line = document.createElement("span");
  line.textContent =
    `${slot}: ${meal.name}` + (meal.prep_minutes ? ` - ${meal.prep_minutes} min` : "");
  li.appendChild(line);

  if (meal.ingredients?.length) {
    const sub = document.createElement("p");
    sub.className = "note";
    sub.textContent = meal.ingredients.map(quantityLine).join(", ");
    li.appendChild(sub);
  }
  if (meal.notes) {
    const notes = document.createElement("p");
    notes.className = "note";
    notes.textContent = meal.notes;
    li.appendChild(notes);
  }
  return li;
}

function renderPlan(weekPlan) {
  const container = $("plan-body");
  container.replaceChildren();
  const days = Array.isArray(weekPlan?.days) ? weekPlan.days : [];
  if (days.length === 0) {
    // Only when there is genuinely no `days` array. A plan whose days are all
    // empty is a different thing and says so below.
    const pre = document.createElement("pre");
    pre.textContent = JSON.stringify(weekPlan, null, 2);
    container.appendChild(pre);
    return;
  }

  if (weekPlan.summary) {
    const summary = document.createElement("p");
    summary.textContent = weekPlan.summary;
    container.appendChild(summary);
  }

  for (const day of days) {
    const article = document.createElement("article");
    const heading = document.createElement("h4");
    heading.textContent = day.day || "Day";
    article.appendChild(heading);

    const ul = document.createElement("ul");
    for (const slot of MEAL_SLOTS) {
      const meal = day[slot];
      if (meal) {
        ul.appendChild(mealItem(slot, meal));
      }
    }
    if (!ul.children.length) {
      const empty = document.createElement("p");
      empty.className = "note";
      empty.textContent = "No meal planned.";
      article.appendChild(empty);
    } else {
      article.appendChild(ul);
    }
    container.appendChild(article);
  }
}

/**
 * What was left off the list, and what it comes to.
 *
 * `already_in_pantry` exists precisely so a user can see *why* something is
 * missing - the schema says as much - and a UI that drops it turns a
 * deliberate omission into an apparent bug in the list.
 */
function renderPantry(id, list, total) {
  const node = $(id);
  const pantry = Array.isArray(list?.already_in_pantry) ? list.already_in_pantry : [];
  const sum = total ?? list?.estimated_total;
  const parts = [];
  if (pantry.length) {
    parts.push(`Left off, already in your pantry: ${pantry.join(", ")}.`);
  }
  if (sum != null) {
    parts.push(`Estimated total: ${Number(sum).toFixed(2)}.`);
  }
  node.textContent = parts.join(" ");
  node.hidden = parts.length === 0;
}

function handleRunResponse(response) {
  resetAgentPanels();

  if (response.status === "awaiting_clarification") {
    $("clarify-question").textContent =
      response.pending?.question || "The planner needs one more detail.";
    $("clarify").hidden = false;
    setStatus("agent-status", "The run is suspended, waiting on your answer.");
    return;
  }

  if (response.status === "awaiting_review") {
    pendingGroceryList = response.pending?.grocery_list ?? null;
    fillTable("grocery-body", groceryRows(pendingGroceryList), { editable: true });
    $("review-cost").textContent =
      response.pending?.estimated_cost != null
        ? `Estimated cost: ${response.pending.estimated_cost.toFixed(2)}`
        : "";
    renderPantry("review-pantry", pendingGroceryList);
    $("review").hidden = false;
    setStatus("agent-status", "A plan is ready and the grocery list is waiting for you.");
    return;
  }

  if (response.status === "blocked") {
    $("blocked-reason").textContent =
      response.blocked_reason || "The safety guard refused every plan it was given.";
    $("blocked").hidden = false;
    setStatus("agent-status", `Blocked after ${response.attempts} attempt(s).`, "error");
    return;
  }

  renderPlan(response.week_plan);
  const rows = groceryRows(response.grocery_list);
  $("final-grocery").hidden = rows.length === 0;
  $("final-grocery-heading").hidden = rows.length === 0;
  fillTable("final-grocery-body", rows);
  renderPantry("final-pantry", response.grocery_list, response.estimated_cost);
  $("citations").textContent = response.citations?.length
    ? `Drew on your recipes: ${response.citations.join(", ")}`
    : "No recipe of yours was cited; the plan came from the model alone.";
  $("plan").hidden = false;
  setStatus("agent-status", `Done, after ${response.attempts} attempt(s).`, "ok");
}

async function runAgent(event) {
  event.preventDefault();
  const requestText = $("agent-input").value.trim();
  if (!requestText) {
    return;
  }
  resetAgentPanels();
  setStatus("agent-status", "Planning - several model calls, so give it a moment...");
  $("agent-run").disabled = true;
  try {
    handleRunResponse(
      await api("/agent/run", {
        method: "POST",
        json: {
          session_id: SESSION_ID,
          request_text: requestText,
          include_public_recipes: $("agent-public").checked,
        },
      }),
    );
  } catch (error) {
    setStatus("agent-status", error.message, "error");
  } finally {
    $("agent-run").disabled = false;
  }
}

async function answerClarification(event) {
  event.preventDefault();
  const answer = $("clarify-answer").value.trim();
  if (!answer) {
    return;
  }
  setStatus("agent-status", "Planning with that...");
  try {
    handleRunResponse(
      await api("/agent/resume", {
        method: "POST",
        json: { session_id: SESSION_ID, clarification: { answer } },
      }),
    );
    $("clarify-answer").value = "";
  } catch (error) {
    setStatus("agent-status", error.message, "error");
  }
}

async function approveGroceries() {
  // Read the inputs back and rebuild a GroceryList of the same shape the
  // server sent. It saves an edited list as the user left it rather than
  // regenerating it, so whatever goes up here is what the run finishes with
  // and what anything downstream reads: a flat {name: "500"} would quietly
  // throw away every unit, `already_in_pantry` and `estimated_total`.
  const items = [];
  let changed = false;
  for (const input of $("grocery-body").querySelectorAll("input[data-item]")) {
    const item = { ...JSON.parse(input.dataset.item) };
    if (input.value !== input.defaultValue) {
      changed = true;
      // Keep it a number where it was one. A quantity the user typed as prose
      // ("a handful") is kept verbatim rather than turned into null, since the
      // point of the edit is that it is theirs.
      const asNumber = Number(input.value);
      item.quantity =
        input.value.trim() === ""
          ? null
          : Number.isFinite(asNumber)
            ? asNumber
            : input.value;
    }
    items.push(item);
  }
  const edited = {
    items,
    // Carried through untouched: neither is editable here, and dropping them
    // is how the shape gets lost.
    already_in_pantry: pendingGroceryList?.already_in_pantry ?? [],
    estimated_total: pendingGroceryList?.estimated_total ?? 0,
  };
  setStatus("agent-status", "Finishing the run...");
  $("approve").disabled = true;
  try {
    handleRunResponse(
      await api("/agent/resume", {
        method: "POST",
        json: {
          session_id: SESSION_ID,
          decision: changed
            ? { action: "edit", edited_list: edited }
            : { action: "approve" },
        },
      }),
    );
  } catch (error) {
    setStatus("agent-status", error.message, "error");
  } finally {
    $("approve").disabled = false;
  }
}

/* -- wiring ------------------------------------------------------------ */

async function signIn() {
  await msalApp.loginRedirect({ scopes: [CONFIG.API_SCOPE] });
}

async function signOut() {
  await msalApp.logoutRedirect({ account });
}

async function showSignedIn() {
  $("sign-in").hidden = true;
  $("sign-out").hidden = false;
  $("who").hidden = false;
  $("app").hidden = false;
  try {
    await loadMe();
    await listDocuments();
  } catch (error) {
    setStatus("allergies-status", error.message, "error");
  }
}

async function main() {
  const problem = configProblem();
  if (problem) {
    const node = $("config-problem");
    node.textContent = problem;
    node.hidden = false;
    $("sign-in").disabled = true;
    return;
  }

  $("sign-in").onclick = signIn;
  $("sign-out").onclick = signOut;
  $("allergies-form").onsubmit = saveAllergies;
  $("upload-form").onsubmit = upload;
  $("search-form").onsubmit = search;
  $("agent-form").onsubmit = runAgent;
  $("clarify-form").onsubmit = answerClarification;
  $("approve").onclick = approveGroceries;

  try {
    await initAuth();
  } catch (error) {
    const node = $("config-problem");
    node.textContent = `Sign-in could not be set up: ${error.message}`;
    node.hidden = false;
    return;
  }

  if (account) {
    await showSignedIn();
  }
}

main();
