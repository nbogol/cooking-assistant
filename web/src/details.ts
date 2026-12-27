import { duration } from "./format";
import { measured, type Unit } from "./temperature";

/** Every field Miele sent, as text. An unknown field shows under Miele's own name. */
export interface Details {
  values: [string, string][];
  empty: string[];
}

const LABELS: Record<string, string> = {
  status: "Status",
  ProgramID: "Program",
  programType: "Program type",
  programPhase: "Phase",
  remainingTime: "Remaining time",
  startTime: "Start time",
  elapsedTime: "Elapsed time",
  temperature: "Temperature",
  targetTemperature: "Target",
  coreTemperature: "Food probe",
  coreTargetTemperature: "Food probe target",
  signalInfo: "Needs attention",
  signalFailure: "Failure",
  signalDoor: "Door open",
  "remoteEnable.fullRemoteControl": "Full remote control",
  "remoteEnable.smartGrid": "Smart grid",
  "remoteEnable.mobileStart": "MobileStart",
  ambientLight: "Ambient light",
  light: "Light",
  spinningSpeed: "Spin speed",
  dryingStep: "Drying level",
  ventilationStep: "Fan level",
  plateStep: "Plate level",
  ecoFeedback: "Eco feedback",
  batteryLevel: "Battery level",
  type: "Device type",
  deviceName: "Name",
  protocolVersion: "Protocol version",
  "deviceIdentLabel.fabNumber": "Serial number",
  "deviceIdentLabel.fabIndex": "Fabrication index",
  "deviceIdentLabel.techType": "Model",
  "deviceIdentLabel.matNumber": "Material number",
  "deviceIdentLabel.swids": "Software IDs",
  "xkmIdentLabel.techType": "Network module",
  "xkmIdentLabel.releaseVersion": "Network module version",
};
const TIMES = ["remainingTime", "startTime", "elapsedTime"];
const NO_VALUE = -32768;

type Fields = Record<string, unknown>;
const isFields = (value: unknown): value is Fields =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/** The text of one value, or null if there is none. */
function text(value: unknown, shownIn: Unit): string | null {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (Array.isArray(value)) return value.map((v) => text(v, shownIn)).filter((t) => t !== null).join(", ") || null;
  if (!isFields(value)) return String(value);
  if (!("value_raw" in value)) return JSON.stringify(value);
  const { value_raw: raw, value_localized: name, unit } = value;
  if (raw === null || (typeof raw === "number" && raw <= NO_VALUE)) return null;
  if (typeof raw === "number" && (unit === "Celsius" || unit === "Fahrenheit")) {
    return unit === "Celsius" ? measured(raw / 100, shownIn) : `${Math.round(raw / 100)} °F`;
  }
  if (name === null || name === undefined || name === "") return `Code ${raw}`;
  return unit ? `${name} ${unit}` : String(name);
}

export function details(fields: Fields, shownIn: Unit, skip: string[] = []): Details {
  const found: Details = { values: [], empty: [] };
  const add = (key: string, value: unknown) => {
    if (isFields(value) && !("value_raw" in value) && Object.keys(value).length) {
      for (const [name, inner] of Object.entries(value)) add(`${key}.${name}`, inner);
      return;
    }
    // The page shows the first temperature elsewhere; an oven may send more than one.
    if (skip.includes(key) && !(Array.isArray(value) && value.length > 1)) return;
    const label = LABELS[key] ?? key;
    const shown =
      TIMES.includes(key) && Array.isArray(value) && value.length === 2
        ? duration(value[0] * 60 + value[1])
        : text(value, shownIn);
    if (shown === null) found.empty.push(label);
    else found.values.push([label, shown]);
  };
  for (const [key, value] of Object.entries(fields)) add(key, value);
  return found;
}
