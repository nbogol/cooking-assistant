import { useCallback, useEffect, useState } from "react";
import { api, type Options, type Program } from "../api";
import { duration } from "../format";
import { setting, useUnit } from "../temperature";

const ACTIONS: Record<string, string> = {
  processAction: "Program",
  light: "Light",
  powerOn: "Turn on",
  powerOff: "Turn off",
  deviceName: "Rename the oven",
  programId: "Change program",
  targetTemperature: "Change temperature",
  startTime: "Delayed start",
  ambientLight: "Ambient light",
  ventilationStep: "Fan level",
  colors: "Colors",
  modes: "Modes",
  runOnTime: "Run-on time",
};
const VALUES: Record<string, Record<string, string>> = {
  processAction: { 1: "start", 2: "stop", 3: "pause" },
  light: { 1: "turn on", 2: "turn off" },
};
const PROGRAM_STATUS = {
  usable: "Usable",
  untested: "Not tested, not offered here",
  fails: "Refuses to start",
};

function describe([name, value]: [string, unknown]): { text: string; accepted: boolean } {
  const label = ACTIONS[name] ?? name;
  if (Array.isArray(value)) {
    const values = value.map((v) =>
      typeof v === "object" ? JSON.stringify(v) : (VALUES[name]?.[String(v)] ?? String(v)),
    );
    return { text: values.length ? `${label}: ${values.join(", ")}` : label, accepted: values.length > 0 };
  }
  return { text: label, accepted: Boolean(value) };
}

export function OptionsPanel({ saved }: { saved: Program[] }) {
  const unit = useUnit();
  const [options, setOptions] = useState<Options | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setOptions(await api.options());
      setError(null);
    } catch (problem) {
      setOptions(null);
      setError((problem as Error).message);
    }
    setLoading(false);
  }, []);
  useEffect(() => void load(), [load]);

  const actions = Object.entries(options?.actions ?? {}).map(describe);
  const live = Boolean(options?.programs.length);
  const programs: Options["programs"] = live
    ? options!.programs
    : saved.map((p) => ({ ...p, status: "usable" }));

  return (
    <section aria-labelledby="options-title">
      <h2 id="options-title">Available options</h2>
      <button onClick={load} disabled={loading}>
        {loading ? "Asking the oven…" : "Ask again"}
      </button>
      {error && <p className="banner attention">{error}</p>}

      {options && (
        <>
          <h3>The oven accepts now</h3>
          <ul>
            {actions.filter((a) => a.accepted).map((a) => <li key={a.text}>{a.text}</li>)}
          </ul>
          <p className="note">
            Not now:{" "}
            {actions
              .filter((a) => !a.accepted)
              .map((a) => a.text)
              .join(", ") || "–"}
          </p>
          <p className="note">
            This page itself uses start, stop and turn off (only if a stop is not confirmed, or
            nobody comes when the oven waits).
          </p>
        </>
      )}

      {!loading && (
        <>
          <h3>Programs you can request</h3>
          {!live && (
            <p className="note">
              The oven did not list its programs; it may not while it is off. This is the saved
              list.
            </p>
          )}
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>Program</th>
                  <th>Temperature</th>
                  <th>Step</th>
                  <th>Longest</th>
                  <th>Use</th>
                </tr>
              </thead>
              <tbody>
                {programs.map((p) => (
                  <tr key={p.program_id} className={p.status}>
                    <td>
                      {p.name || "(no name)"} <small>ID {p.program_id}</small>
                    </td>
                    <td>
                      {p.min_c === p.max_c
                        ? setting(p.min_c, p.step_c ?? 1, unit)
                        : `${setting(p.min_c, p.step_c ?? 1, unit)} to ${setting(p.max_c, p.step_c ?? 1, unit)}`}
                    </td>
                    <td>{p.step_c ? `${p.step_c} °C` : "–"}</td>
                    <td>{p.max_minutes ? duration(p.max_minutes) : "–"}</td>
                    <td>{PROGRAM_STATUS[p.status]}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      <h3>You can see</h3>
      <p>
        Everything Miele sends is under "Oven state". It says whether the oven wants attention, but not
        the text on its display.
      </p>
      <h3>Not available through Miele</h3>
      <p>
        Humidity, bursts of steam, crisp function, booster, food probe target, and changing a step
        while it runs.
      </p>
    </section>
  );
}
