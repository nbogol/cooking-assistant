# cooking-assistant

One web page to control a Miele DGC 7440 steam oven.

```
React page (web/) --REST--> FastAPI (server/) --> Miele cloud --> oven
```

What it can do:

- Start a cooking mode (the supported modes), or several steps one after another.
- Stop it. The oven's own timer is not set, so the server times each step, from when the oven is hot, and stops it.
- Detect that the oven wants someone. Sous-vide is the only program seen waiting for a confirmation. The oven also signalled
  when it wanted water during a rinse. The server checks for both signs after every program, but Miele never says *what* the
  oven wants.

**Stay near the oven while it cooks.** If this computer sleeps, loses power or goes offline, or the server is killed, the
oven keeps heating. Closing the server with Ctrl+C stops the oven first: wait until it has closed.

## Set up (once)

```bash
pip install -r server/requirements.txt
npm --prefix web install
python server/miele_api.py login      # needs MIELE_CLIENT_ID and MIELE_CLIENT_SECRET in .env
```

The login needs port 8000 to be free for a moment.

## Run

```bash
npm --prefix web run build            # after a change to the page
python server/main.py                 # then open http://localhost:8200
```

Turn the oven on, stay at its main menu and touch MobileStart. Then press **Enable** on the page.

The server asks Miele for the oven's state only while a page is enabled. A page starts disabled; **Disable** or closing the
page ends its requests. It also disables itself after the oven was idle, finished or not responding for 3 minutes in a row
(`auto_disable_seconds`). Each open page has its own button.

**What this app starts only cooks while a page is enabled.** The oven's own timer is not set, so the server stops it when

- you press **Disable** on any page, or
- the last enabled page is closed or loses its connection, after 10 seconds (`page_lost_seconds`). A reload is quicker than
  that and takes over again.

Programs started by hand at the oven are left alone. The server notes what it starts in `server/.data/started_program.json`
until the end is confirmed. A program that does not match the note, or that has the oven's own timer set, is not ours. After a
crash the restarted server uses the note to stop what it had left cooking. **Stop** ends any program.

If a stop cannot be confirmed, for example without internet, the server tries again every 30 seconds until it can.

To work on the page, run `npm --prefix web run dev` next to the server and open http://localhost:5200. In PyCharm, the run
configuration "Server + Vite + Web" does all of this.

## Settings

All settings and timeouts are in `config/app-config.json5`. Restart the server after a change. The page has no login, so
the server listens on this computer only.

## Log

The server logs to the terminal: every request to Miele (`Miele ->`) and its answer (`Miele <-`), requests from the page,
changes of the oven's state, and the steps of a run. Set `log_level` to `"DEBUG"` to also see Miele's full answers and the
page's regular status requests. Tokens, credentials and the oven's serial number are left out.

## Tests

```bash
cd server && python -m pytest         # uses a simulated oven
```

How the oven behaves is described in `docs/oven-behavior.md`.
