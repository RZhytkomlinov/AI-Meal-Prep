# ADR 0003: Identity and retrieval scope never travel as model arguments

**Status:** accepted · **Date:** 2026-12-11

## Context

The agent reaches three MCP tool servers and a recipe search tool. The obvious
shape - the one the first implementation had - is a tool signature like
`check_stock(user_id: str, item: str)`, because the model knows whose request
it is handling and the tool needs to know too.

That makes the user id a value the model *chooses*. A model that can name a
user id can be argued into naming a different one, and the text doing the
arguing can arrive inside a retrieved recipe rather than from the user.

The same applies to retrieval scope. `search_recipes` originally took
`include_public`, which decides whether another user's uploaded text enters
this run's context - so the flag that admits untrusted text could be set by
the model reading it.

## Decision

Neither is a tool argument.

- MCP tools take no `user_id`. It arrives as an `X-User-Id` transport header,
  set when the API builds its client, and the servers verify the shared secret
  with `hmac.compare_digest`. The servers are `stateless_http=True`, or a tool
  call could observe the first request's context in a session and act for the
  wrong user.
- `search_recipes` has no `include_public` argument. The flag is fixed when
  the tool is constructed, from the request body, before the model sees
  anything.
- Allergies are loaded from SQL in the request handler, not taken from the
  body, so a client cannot omit one either.

## Consequences

- The blast radius of a successful injection is bounded by what the caller
  already decided. The model can be talked into asking a bad question; it
  cannot be talked into asking it about somebody else.
- Two regression tests exist specifically to keep the signatures shut:
  `test_no_pantry_tool_accepts_a_user_id_argument` and
  `test_recipe_search_tool.py`.
- The tool servers must stay on the API's own network. The internal token is a
  shared secret, not a per-user credential, so it identifies the caller and
  nothing finer.

## Alternatives

- **Validate the id against the session inside each tool.** Every server then
  needs the session, and the check has to be remembered in every new tool.
  A value that is never supplied cannot be validated wrongly.
- **Per-user tokens to the MCP servers.** Correct, and more machinery than
  three internal services behind one API need; worth revisiting if they are
  ever reachable from outside.
