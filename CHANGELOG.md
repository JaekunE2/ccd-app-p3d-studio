# Changelog

## 1.0.4
- CCD add-on: requires the hub's web-apps plugin; served under the hub URL and token; GPU steps go through `ccd gpu run`.

## 1.0.3
- Editor: neutral placeholder texts; the sample scene drops file-list entries whose files are gone.

## 1.0.2
- Updates keep the Python environment, app-local data and logs (keepOnUpdate).

## 1.0.1
- Start no longer keeps the hub's Start action waiting: the server is launched without inheriting its output
  handles; its log is logs/server.log.

## 1.0.0
- First store release: viewer (cloud, camera path, mesh, textured mesh, splats) and point-cloud editor (layers, ICP /
  global alignment, lasso cuts, crop boxes, merged save) packaged as an Agent CLI Hub app.
- All locations are install settings (`src/paths.py`); loopback-only by default.
- "Make sample scene" writes a synthetic room and two overlapping scans to try the viewer and the editor.
