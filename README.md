# cooking-assistant

One web page to control a Miele DGC 7440 steam oven.

```
React page (web/) --REST--> FastAPI (server/) --> Miele cloud --> oven
```

What it can do:

- Start a cooking mode (the supported modes), or several steps one after another.
- Fill in the steps for you: type what you want to cook (see "What do you want to cook?").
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

## What do you want to cook?

Type a dish, with or without details. Claude answers with what to do and fills in the program steps, or asks one question first.
Choose whether the food is frozen, from the fridge or at room temperature; if you do not, Claude asks when it matters.
Refine the answer in the same field ("crispier", "it is 2 kg"); **Start over** clears the conversation and the program steps. **It never starts the oven:** check the steps, then press Start.
AI can be wrong, so check meat, poultry and fish with a thermometer.

The server checks every step against the oven's limits. Steps run without a pause, so when food must be taken out in between
(always after Sous-vide), it plans the first part only; ask for the next part afterwards.

Claude starts from the times in `config/cooking-times.md`: the charts from the oven's manual, and **your own notes** at the top.
Add a line there after cooking ("potato wedges, 1 kg: 35 minutes, not 40"); it counts from the next question on. The manual
has no times for roasting and baking, so those still come from what Claude knows, until you add a note.

It needs an API key from https://platform.claude.com (paid by use, separate from a claude.ai plan) in `.env`:

```
ANTHROPIC_API_KEY=...
```

Restart the server after adding it. Without a key, only this field is switched off. Set a spend limit in the Console: the
page has no login, so anyone who can open it can use the field. What you type and the steps in the form go to Anthropic;
nothing from Miele does. The model and other settings are under `planner` in `config/app-config.json5`.

## Run in Docker (mele01, port 8081)

In a copy of this project on mele01 that has `.env` and `server/.data/miele_tokens.json`:

```bash
docker compose up -d --build          # then open http://mele01:8081
docker compose logs -f
docker compose down                   # stops the oven first; may take minutes, let it finish
```

- **There is no login: anyone on the network who can reach port 8081 can control the oven.** Do not forward it to the internet.
- The page only opens under the names in `COOKING_ALLOWED_HOSTS` in `docker-compose.yml`.
- Run only one server at a time: here or on mele01, not both. They do not know about each other's programs.
- Do not reboot mele01 while cooking: the system may not wait until the oven has stopped. The container starts again
  after a reboot and then stops what it had left cooking.
- After a change in `config/`: `docker compose restart app`. After a change in the code: `docker compose up -d --build`.

To link the Miele account on mele01 instead of copying the tokens, connect with `ssh -L 8000:127.0.0.1:8000 mele01`, then run
`mkdir -p server/.data && docker compose build && docker compose run --rm login` and open the link on your own computer.

## Settings

All settings and timeouts are in `config/app-config.json5`. Restart the server after a change. The page has no login, so
the server listens on this computer only (in Docker: on the network).

## Log

The server logs to the terminal: every request to Miele (`Miele ->`) and its answer (`Miele <-`), requests from the page,
changes of the oven's state, and the steps of a run. Set `log_level` to `"DEBUG"` to also see Miele's full answers and the
page's regular status requests. Tokens, credentials and the oven's serial number are left out.

## Tests

```bash
cd server && python -m pytest         # uses a simulated oven
```

How the oven behaves is described in `docs/oven-behavior.md`.
