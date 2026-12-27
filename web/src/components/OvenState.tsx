import { useState } from "react";
import type { Program, Status } from "../api";
import { details } from "../details";
import { clock } from "../format";
import { measured, setting, stepOf, useUnit } from "../temperature";

// Shown first, with better words than the general list has.
const SHOWN_FIRST = [
  "status", "ProgramID", "programPhase", "temperature", "targetTemperature", "signalDoor", "light",
  "signalInfo", "remoteEnable.mobileStart",
];

function Values({ values, old }: { values: [string, string][]; old: boolean }) {
  return (
    <dl className={old ? "state old" : "state"}>
      {values.map(([name, value]) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

const either = (value: boolean | null, yes: string, no: string) =>
  value === null ? "–" : value ? yes : no;

interface Props {
  status: Status | null;
  programs: Program[];
  offline: boolean;
  polling: boolean;
  cooking: boolean; // a run of this server
  stopping: boolean;
  autoDisabled: boolean;
  onToggle: () => void;
}

export function OvenState({
  status,
  programs,
  offline,
  polling,
  cooking,
  stopping,
  autoDisabled,
  onToggle,
}: Props) {
  const unit = useUnit();
  const [showJson, setShowJson] = useState(false);
  const oven = status?.oven;
  const old = offline || !polling || Boolean(status?.error);
  const values: [string, string][] = oven
    ? [
        ["Status", oven.status_name || `Code ${oven.status}`],
        [
          "Program",
          oven.rinsing
            ? "Cleaning"
            : oven.program
              ? oven.program_name || `ID ${oven.program}`
              : "None",
        ],
        ["Phase", oven.phase || "–"],
        ["Started", oven.cooking ? (oven.started_here ? "From this page" : "Not from this page") : "–"],
        ["Temperature", measured(oven.celsius, unit)],
        ["Target", setting(oven.target, stepOf(programs, oven.program), unit)],
        ["Door", either(oven.door_open, "Open", "Closed")],
        ["Light", either(oven.light_on, "On", "Off")],
        ["MobileStart", either(oven.mobile_start, "Ready", "Not lit")],
        ["Needs attention", either(oven.wants_attention, "Yes", "No")],
      ]
    : [];

  const more = details(oven?.raw ?? {}, unit, SHOWN_FIRST);
  const device = details(oven?.device ?? {}, unit);
  const empty = [...more.empty, ...device.empty];

  return (
    <section aria-labelledby="state-title">
      <h2 id="state-title">Oven state</h2>
      <div className="polling">
        <button
          className={polling ? undefined : "enable"}
          onClick={onToggle}
          disabled={stopping}
          aria-describedby="polling-note"
        >
          {polling ? "Disable" : "Enable"}
        </button>
        <span id="polling-note" className="note">
          {stopping
            ? "Stopping the oven. The server asks Miele until that is confirmed."
            : polling && cooking
              ? "The oven is cooking. Pressing Disable or closing this page stops it."
            : polling && oven?.cooking && !oven.started_here
              ? "This program was not started here. It goes on if you press Disable or close this page."
            : polling
              ? "The oven's state is read from Miele until you press Disable or close this page."
              : autoDisabled
                ? "Disabled automatically: the oven was idle or did not respond."
                : "Miele is not being asked by this page."}
        </span>
      </div>
      {polling && status?.error && <p className="banner attention">{status.error}</p>}
      {oven ? (
        <>
          <Values values={[...values, ...more.values]} old={old} />
          {device.values.length > 0 && (
            <details className="device">
              <summary>Device</summary>
              <Values values={device.values} old={false} />
            </details>
          )}
          {empty.length > 0 && <p className="note">Sent without a value: {empty.join(", ")}.</p>}
          <button
            className="json"
            aria-expanded={showJson}
            onClick={() => setShowJson(!showJson)}
          >
            {showJson ? "Hide JSON" : "Show JSON"}
          </button>
          {showJson && (
            <pre className="scroll">
              {JSON.stringify({ ident: oven.device, state: oven.raw }, null, 2)}
            </pre>
          )}
        </>
      ) : (
        polling && !status?.error && <p>Reading the oven…</p>
      )}
      {status?.read_at && (
        <p className="note">
          {old ? "Old values, last read at " : "Read at "}
          {clock(status.read_at)}
        </p>
      )}
    </section>
  );
}
