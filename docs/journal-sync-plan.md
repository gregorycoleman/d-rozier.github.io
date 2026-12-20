# Plan: make the journal page sync through the server (step 4)

> **Status:** built as below. Tested in headless Chrome with two browser profiles against `server.py` and a temporary MariaDB. Not yet tested: two tabs of the journal open in one browser, and real use on the NAS and a Mac. Images deleted from the journal stay on the server.

## When sync is on
- Only when the page comes from `server.py`. The server adds a marker to the page as it sends it, so the public site never tries to sync and works exactly as before.
- IndexedDB stays the working copy: every change saves there first, as now, so the journal works when the NAS or the server is down.

## Sending changes
- `Store.put` and `Store.del` also add the key to a waiting list, which is saved in IndexedDB so it survives closing the tab.
- About a second after the last change, each waiting item is sent along with the version it started from.
- If accepted, it's removed from the list. If it's refused as out of date, the two versions are merged and the result is sent.

## Getting changes
- At startup, when you return to the tab, when the network comes back, every minute, and from "Sync now".
- Incoming items are saved locally and the screen refreshes. An item with unsent changes here is merged instead of replaced.
- While you're typing, the refresh waits, as it already does today.

## Merging
- Each computer keeps the last synced copy of every item, so it can tell what each side changed since then.
- If only one side changed something, that change wins. This also carries deletions, so a deleted trade doesn't come back.
- If both changed the same trade tag, note or journal text, the newer wins. Text is kept from both sides, with a line between, so nothing typed is lost.
- Settings follow the same rules field by field. Setups and their rules are matched by id.

## Images
- Gallery images are sent by `PUT /api/images`, and their entry records the image's name instead of the image. Other computers show it straight from the server.
- Trade screenshots are small (about 240 KB), so they travel inside their item.

## Special cases
- **First connection:** download everything, then send anything only this browser has, using the backup restore's merge rules.
- **The database was replaced:** start over the same way.
- **Two tabs in one browser:** only one sends and fetches at a time.
- **Delete all data:** choose "everywhere", or "reset this browser", which clears it and downloads again.

## On screen
- The badge in the top bar shows "Synced", "N changes waiting" or "Can't reach the server".
- Settings gets a Sync card: status, last sync, changes waiting, "Sync now" and the last error.

## Backups
- **Export** still works and saves everything. Gallery images that came from another computer are downloaded first, so the file is complete.
- **Restore** still works. What it restores is then synced to every computer.
- Keep exporting now and then. A deletion syncs to every computer, and a backup is the way to undo it.

## Build order, each part tested before the next
1. The marker and the Sync card, read-only.
2. Days, notes and settings: send, fetch and merge.
3. Deletions, first connection and a replaced database.
4. Images, then the backup changes.
5. Move your journal over with export and restore.

## Testing
- Headless Chrome against `server.py` and a temporary MariaDB, with two browser profiles for two computers.
- Everything temporary goes in ignored folders inside the repo and is deleted afterwards.
- Cases: offline, the same day edited in both, deletions, two tabs, large days, images, backups made before and after sync.
