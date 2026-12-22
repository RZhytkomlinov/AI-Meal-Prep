# Vendored dependency

`msal-browser.min.js` is `@azure/msal-browser` **5.32.0**, exactly as npm
publishes it:

```
https://cdn.jsdelivr.net/npm/@azure/msal-browser@5.32.0/lib/msal-browser.min.js
```

It is committed rather than fetched from a CDN at page load. This UI has no
build step and nobody rebuilds it after it ships, so a CDN reference with no
integrity hash would let a third party change the script that handles the
access tokens, under a page that otherwise never changes. The file's first
line carries the version banner, so what is here is checkable against the
published artefact.

To replace it, download the version you want to the same path and update this
file and the comment in `../index.html`. Nothing else refers to the version.
