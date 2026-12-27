# Miele DGC 7440: what we can do and how

Programs come from `server/capabilities/dgc7440.json`. `OvenControl` in `server/oven_control.py` follows these steps.
The waiting times are in `config/app-config.json5`.

## Programs

| ID | Name in the API | Name on the oven | Temperature | Step | Longest | Start |
|---|---|---|---|---|---|---|
| 36 | Convection Bake | - | 30-230 °C (86-446 °F) | 5 °C | 12 h | From the app |
| 24 | Conventional heat | SURROUND | 30-230 °C (86-446 °F) | 5 °C | 12 h | From the app |
| 8 | Steam cooking | Steam-cooking | 40-100 °C (104-212 °F) | 5 °C | 10 h | From the app |
| 25 | Top heat | Browning | 100-230 °C (212-446 °F) | 5 °C | 12 h | From the app |
| 29 | Fan grill | Convection Broil | 50-230 °C (122-446 °F) | 5 °C | 6 h | From the app |
| 72 | Sous-vide | - | 45-90 °C (113-194 °F) | 1 °C | 10 h | **At the oven** |

The oven also lists these, which we have never started: Intensive bake (14), Bottom heat (31), Cake plus (18) and one without
a name (37). Full grill (10) and Economy grill (11) are listed but refuse to start (HTTP 500).

For each stage we set the program, the temperature and how long to cook. Stages can follow each other hands-free, except
that Sous-vide needs someone at the oven to start it, so plan it first. Go from cooler to hotter: a stage below the oven's
current temperature first waits for it to cool.

Not available through the API: humidity, bursts of steam, crisp function, booster, food probe target, or changing a stage
while it runs. To change anything, stop and start a new stage.

## Before cooking

The oven is on, at the main menu, with MobileStart lit (`status` 2, `ProgramID` 0, `mobileStart` true). For Steam cooking and
Sous-vide, fill the water container.

## Run a stage

1. `PUT /devices/{id}/programs` with `{"programId": 36, "temperature": 80}`. Temperature in whole °C. **Never send a
   duration**: with one, STOP does not end the program.
2. Wait for `status` 6 (Pause) **and** `targetTemperature` equal to ours. The program's default target shows first.
3. `PUT /devices/{id}/actions` with `{"processAction": 1}` (START). `status` becomes 5 (In use).
4. Wait for the phase "Process running": the oven is hot. Start our own timer.
5. When the time is up, send `{"processAction": 2}` (STOP). Done when `status` is 2 and `ProgramID` is 0.
6. Start the next stage.

If a start gets no answer, read the status; never send it again blindly. A stop counts only when the status confirms it.

## When the oven waits for the user

The API never sends the text on the display. The oven is waiting when, after loading a program, either is true:

- `status` is 2 (On), our program is loaded, and `processAction` in `GET /actions` is empty
- `signalInfo` is true

Then:

1. Tell the user to go to the oven and follow its display until it is heating. For Sous-vide: it asks to place the rack on
   level 2; press OK, and START if it asks.
2. Carry on once `status` is 5. If `ProgramID` becomes 0, the user cancelled.
3. A START refused right after the user confirms is normal: the oven is starting by itself.
4. No response for 15 minutes: shut the oven off.

## Stop and shut off

- End a stage: `{"processAction": 2}`.
- Shut the oven off: `{"powerOff": true}`, then check for `status` 1 (Off). `ProgramID` 334 means it is running its cleaning
  program: not cooking, and it cannot start a stage until that ends.

## Details that matter

**Starting**

- Loading a program takes 1-2 s, once up to 8 s. The default target can show for the first 1-3 s after that.
- A new program is refused (HTTP 400) while the oven is cooking, paused or Finished, and while Sous-vide is still loaded.
  Stop first; a running program cannot be replaced.
- From START to In use takes 1-6 s. Pause in between is normal.
- `GET /programs` returned HTTP 500 while the oven was off on 2026-12-25, but worked while it was off on 2026-12-26.

**Heating and timing**

- "Heating-up phase" is code 7940 when heating and 7941 when cooling down to the target; "Process running" is 7938.
- Cooling is slow: 63 to 50 °C took over 5 minutes. Steam cooking and Sous-vide took about 3.5 minutes to reach 70-75 °C, and
  Sous-vide showed no rise for the first 90 s.
- `remainingTime` stays 0 without a duration, so count the time ourselves, by our own clock.
- The reported temperature may be pinned to the target while cooking: it often dropped by 10 °C within seconds of STOP. Check
  the real temperature with an oven thermometer.
- 5 °C steps: 150 °F is not possible, it becomes 65 °C (149 °F).
- The API only takes °C. Miele's US manual (no. 11 923 940) prints settings as the nearest 5 °F, except 100 °C = 212 °F,
  200 °C = 395 °F and 230 °C = 450 °F; Sous-vide to the degree. The page shows these numbers. Not checked on the display.

**Between stages**

- STOP is confirmed in 1-8 s. The next stage is heating about 10-12 s after STOP. MobileStart stays lit.
- Do not power off between stages.
- The manual says steam reduction follows Steam cooking above about 80 °C. STOP may then take longer: wait for it.

**While cooking the oven accepts only** STOP, light off, rename and power off. This was the same for every program we asked.

**If a duration was sent by mistake**

- The time includes heat-up, and the oven ends in Finished (7), where only power off is offered.
- STOP only asks "Cancel program?" on the display and shows Pause. Unanswered, **the oven resumes heating after about 15 s**.
  A second STOP does not help; power off does end it. So never treat Pause as stopped.

**Waiting for the user**

- The state appears 2-4 s after loading. Check for it after every program, not only Sous-vide.
- STOP is refused in this state. The user can press Cancel, or we can power off, which clears the program.
- `signalInfo` stays false during the Sous-vide message. We saw it true when the oven asked for water while rinsing, so check
  both signs.
- A late OK starts the heating with no timer. Do not stop watching while a program is still loaded.
- Sous-vide always asks: from the main menu, after another stage, when already hot, and with a duration.

**Cleaning program (334)**

- It is not cooking. With "Automatic rinse" on, it started after a power off, and by itself within about 11 minutes of idling
  after steam. The setting is now off in the oven's menu.
- STOP ended it when it was asking for water. Ask the user first.

**Speed of Miele's service:** replies usually took about 1 s on 2026-12-25, but 2 to 13 s on the morning of 2026-12-26. A
stop then takes longer to send and to confirm.

**Errors:** Miele puts the serial number in some messages. Remove it before showing or logging them.

## Not verified yet

- Cooking on the real oven with `OvenControl` and the web page (only tested on a simulated oven)
- Steam above 80 °C, and stages longer than a few minutes
- Whether Browning and Convection Broil reach their temperature, and how well they brown
- Whether `powerOff` reaches Off now that "Automatic rinse" is off
- Whether `signalInfo` is raised while cooking, for example when the water runs out

## Safety

- The oven's own timer is not set. If the server or the internet fails, it keeps heating, so someone must be home and the
  app must raise an alarm.
- If a stop cannot be confirmed, tell the user to turn the oven off by hand.

## Values

| Field | Values |
|---|---|
| `status` | 1 Off, 2 On, 5 In use, 6 Pause, 7 Finished |
| `processAction` | 1 START, 2 STOP |
| `light` | 1 on, 2 off |
| Temperatures in the state | 1/100 °C; -32768 means no value |
