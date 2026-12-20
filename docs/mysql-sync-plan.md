# Plan: sync the journal through MySQL on the Synology

## How it fits together
- Each computer (one Windows PC using WSL, the rest Macs) runs a small Python program, `server.py`. You open `http://localhost:8765`.
- The program serves the journal page and passes changes to MySQL on the Synology, over Tailscale or the home network.
- Each browser keeps a full copy in IndexedDB, so the journal opens and works when the NAS is unreachable, and syncs later.
- Not chosen: running the program on the NAS. That means one install instead of several, plus phone access, but needs a container and Tailscale HTTPS. We can move to it later without a redesign.

## On the Synology
- Create a `journal` database (`utf8mb3_general_ci`) and a user limited to it. Text is stored as escaped JSON, so emoji and accents still work, and keys are case-sensitive. Turn on TCP/IP connections and note the port.
- Allow the database port from Tailscale and the home network, with no router ports open. Keep the database user's host as `%`, not `localhost`, because some connections will be local.
- Tables: `items` (key, value, version, change number, deleted), `images`, and a counter for change numbers.
- Images are stored in 256 KB pieces, so they fit the server's message size limit without changing its settings.
- Add the database to your NAS backups.

## `server.py`, the same file on Mac and WSL
- Python 3 plus PyMySQL, installed in the program's own folder so it doesn't affect anything else.
- API: fetch changes since N, save an item (refused if your copy is out of date), and fetch or store an image.
- Accepts connections only from its own computer, and rejects requests made by other websites.
- The port is fixed, because a different port would look like an empty journal.
- The database address and password live in `server/.env`, kept out of Git. To switch between the Tailscale and local address, change it there.

## Starting it by hand
- Run `./server/start.sh` in a terminal, the same on WSL and Mac.
- It starts the program and shows the address, `http://localhost:8765`. You open the browser yourself. Press Ctrl+C or close the terminal to stop it.
- On the Windows PC the program runs in WSL and the browser runs in Windows.
- The first run installs PyMySQL. Macs may need Python installed first. Setup steps are in `server/README.md`.
- If it's already running, starting it again says so and exits.
- If it stops while the journal is open, changes are kept in the browser and sent next time.
- To update: pull your fork and start it again.

## In the journal (`index.html`)
- Save locally, queue the change, and retry until it's sent.
- Fetch changes at startup, on returning to the tab, and every minute.
- Clashes: fetch the newer version, merge, retry. Trades join by key, and the newest text wins.
- Deletions are stored as markers. "Delete all data" asks: everywhere, or only here.
- Settings shows sync status, changes waiting to be sent, and "Sync now". The normal site is unchanged.

## Steps
1. Test first: connect to the database over Tailscale from WSL and one Mac.
2. Merge `feature/playbook-restore` into your fork, then branch `feature/mysql-sync`.
3. Build `server.py` and its tests, against a separate test database.
4. Add sync for days, notes and settings, then images.
5. Write the start script and docs, and set up WSL and one Mac before the others.
6. Move your journal: on each computer, export a backup from the old address and restore it at the new one. Keep those files until your totals match.

## Checks
- The Windows PC and a Mac: add, edit, delete, work offline, and edit the same day on both.
- Use one browser consistently on each Mac. Safari can clear a site's data after a week without use, so sync before a long break, or use Chrome.
- Restore the database backup once, to prove it works.

## Status
- Done: connection test on WSL (MariaDB 10.11.19, port 3306), `server/server.py`, its tests, `server/start.sh`, and sync in `index.html` (see `docs/journal-sync-plan.md`).
- Next: run the tests against the NAS, move the journal over, and set up a Mac.

## Built so far, where it adds to the plan
- Tables are named `journal_items`, `journal_image_parts` and `journal_meta`. The tests use their own `test_…` tables in the same database and delete them, so no second database is needed.
- JSON over 256 KB is stored compressed, to stay under the server's 1 MB message limit.
- Images are stored under the SHA-256 of their contents, so the same image is never stored twice. Items refer to them by that name.
- Images that nothing refers to any more aren't deleted yet. Decide how in the images part of step 4.
