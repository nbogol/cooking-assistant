export interface Program {
  program_id: number;
  name: string;
  oven_name: string | null;
  min_c: number;
  max_c: number;
  step_c: number;
  max_minutes: number;
  needs_user_at_oven: boolean;
  needs_water: boolean;
}

export interface StepValues {
  program_id: number;
  celsius: number;
  minutes: number;
}

export interface FormSettings {
  programs: Program[];
  max_steps: number;
  refresh_seconds: number;
  auto_disable_seconds: number;
  new_step: StepValues;
  preheat_limit_minutes: number;
  planner_missing: string | null; // why "What do you want to cook?" is switched off
  max_question_chars: number;
}

export type FoodFrom = "frozen" | "fridge" | "room";

export interface Plan {
  question: string | null; // Claude needs to know something first
  title: string;
  todo: string[];
  steps: StepValues[]; // empty: leave the form as it is
}

export interface Exchange {
  request: string;
  plan: Plan;
}

export interface Oven {
  status: number;
  status_name: string;
  program: number;
  program_name: string;
  phase: string;
  celsius: number | null;
  target: number | null;
  door_open: boolean | null;
  light_on: boolean | null;
  mobile_start: boolean;
  wants_attention: boolean;
  ready: boolean;
  cooking: boolean;
  rinsing: boolean;
  started_here: boolean; // by this server, not at the oven
  raw: Record<string, unknown>; // the whole state, as Miele sent it
  device: Record<string, unknown>;
}

export type StepState =
  | "pending"
  | "starting"
  | "heating"
  | "cooking"
  | "done"
  | "stopped"
  | "failed";

export interface Run {
  state: "running" | "stopping" | "done" | "stopped" | "failed";
  message: string;
  steps: (StepValues & { name: string; state: StepState })[];
  seconds_left: number | null;
  events: { time: string; kind: string; message: string }[];
}

export interface Alert {
  level: "attention" | "danger";
  message: string;
}

export interface Status {
  oven: Oven | null;
  read_at: string | null;
  error: string | null;
  polling_required: boolean; // a run needs readings, whatever the page wants
  attach: boolean; // a run is active: a page that was just opened takes over
  quiet: boolean; // the oven is idle or does not respond
  run: Run | null;
  alerts: Alert[];
  can_start: boolean;
  start_blocked: string | null;
  can_stop: boolean;
}

export interface Options {
  actions: Record<string, unknown>;
  programs: {
    program_id: number;
    name: string;
    min_c: number | null;
    max_c: number | null;
    step_c: number | null;
    max_minutes: number | null;
    status: "usable" | "fails" | "untested";
  }[];
  programs_error: string | null;
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api/${path}`, init);
  } catch {
    throw new Error("The server does not answer.");
  }
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = body?.detail;
    throw new Error(
      typeof detail === "string" ? detail : `The server answered with an error (${response.status}).`,
    );
  }
  return body as T;
}

export const api = {
  status: (live: boolean) => call<Status>(`status?live=${live}`),
  programs: () => call<FormSettings>("programs"),
  options: () => call<Options>("options"),
  stop: () => call("stop", { method: "POST" }),
  clearRun: () => call("run", { method: "DELETE" }),
  disable: () => call("disable", { method: "POST", keepalive: true }),
  connect: () => new EventSource("/api/connected"),
  plan: (body: {
    request: string;
    history: Exchange[];
    steps: StepValues[];
    unit: "F" | "C";
    food_from: FoodFrom | null; // null: not chosen
  }) =>
    call<Plan>("plan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  run: (steps: StepValues[]) =>
    call("run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ steps }),
    }),
};
