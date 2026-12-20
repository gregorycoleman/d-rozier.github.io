# Journal sync server

A small program that runs on your own computer, serves the trading journal at <http://localhost:8765> and saves to a MariaDB or MySQL database, so several computers can share one journal.

The journal saves in your browser first, as before, then syncs in the background. It keeps working if the server or the NAS is unreachable, and catches up later. The public site never syncs. How it works: [sync plan](../docs/journal-sync-plan.md).

## What you need

- Python 3.8 or later, on a Mac or in WSL on Windows. On Ubuntu or Debian you may also need `sudo apt install python3-venv`.
- A MariaDB or MySQL database this computer can reach, over Tailscale or your home network.

Run all the commands below from the repo folder.

## 1. Create the database (once)

As the database admin, for example in phpMyAdmin, with a password of your own:

```sql
CREATE DATABASE journal CHARACTER SET utf8mb3 COLLATE utf8mb3_general_ci;
CREATE USER 'journal'@'%' IDENTIFIED BY 'choose-a-long-password';
GRANT ALL PRIVILEGES ON journal.* TO 'journal'@'%';
```

- Use a login that can reach only this database, not your admin login.
- On a Synology, turn on TCP/IP connections in the MariaDB 10 package. If its firewall is on, allow port 3306 from your home network and from Tailscale (`100.64.0.0/10`).
- Don't forward port 3306 on your router.

## 2. Add your details (on each computer)

```
cp server/env.example server/.env
```

Open `server/.env` in an editor and fill in the address and password. To switch between the Tailscale and home network address later, change `DB_HOST` and restart.

`.env` holds your password as plain text. Git ignores it, so don't rename it or copy the password into `env.example`.

## 3. Start it

```
./server/start.sh
```

The first run installs PyMySQL into `server/.venv`. When you see `Database: connected`, open <http://localhost:8765> in your browser. On Windows, use your normal Windows browser.

Press Ctrl+C or close the terminal to stop it.

The first connection creates three tables: `journal_items`, `journal_image_parts` and `journal_meta`.

## If something goes wrong

| Message | What to do |
|---|---|
| `server/.env is missing` | Do step 2. |
| `Fill in … in server/.env` | Add the values it names. |
| `Database: can't connect` | Check `server/.env`, that Tailscale is connected, and that the NAS is on. |
| `The journal is already running` | Open <http://localhost:8765>, or stop the other copy first. |
| `Can't use port 8765` | Another program is using that port. Close it and try again. |

To check the connection step by step, run `python3 server/db_test.py`. It asks for the details itself, and deletes the test table it makes.

## 4. Move your journal over (once)

The journal looks empty at <http://localhost:8765> at first, because browsers store data separately for each address. Your existing journal is still at the old one.

1. On the computer with your journal, open it at the old address and use **Settings → Export backup (JSON)**.
2. Start the server, open <http://localhost:8765>, and use **Settings → Restore backup** with that file.
3. Wait until the badge at the bottom of the side menu says **Synced**.
4. On each other computer, start the server and open <http://localhost:8765>. The journal downloads.

If another computer has entries the first one doesn't, restore its backup there too. Backups merge, so nothing is duplicated.

Keep the backup files until you've checked your totals.

## Using it

- The badge at the bottom of the side menu shows **Synced**, **N changes waiting** or **Can't reach the server**. **Settings → Sync** has the details and **Sync now**.
- Changes from your other computers arrive every minute, and when you return to the tab.
- If two computers change the same thing before syncing, the changes are merged. Text from both is kept, with a "from another computer" line between them. For anything else, the newer change wins.
- **Delete everywhere** deletes your trades, notes and screenshots on every computer. **Reset this browser** clears only this browser's copy and downloads it again.
- Keep exporting backups now and then. A deletion reaches every computer, and a backup is the way to undo it.
- Close the server only when the badge says **Synced**. Unsent changes are kept in the browser either way, but other computers won't see them until this one syncs again.

## Run the tests

After starting the server once, so PyMySQL is installed:

```
server/.venv/bin/python server/test_server.py
```

They use the database in `server/.env`, but only their own `test_…` tables, which they delete at the end.
