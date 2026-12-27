import { useCallback, useEffect, useRef, useState } from "react";
import { api, type Exchange, type FormSettings, type Status, type StepValues } from "./api";
import { CookPlanner } from "./components/CookPlanner";
import { OptionsPanel } from "./components/OptionsPanel";
import { OvenState } from "./components/OvenState";
import { RunProgress } from "./components/RunProgress";
import { StepsEditor, type DraftStep } from "./components/StepsEditor";
import logo from "./miele-logo.svg";
import { UnitContext, type Unit } from "./temperature";

const RETRY_MS = 3000;
const NO_SERVER =
  "The server does not answer. If the oven was cooking, it may still be heating: go and check it.";

const MODEL_KEY = "oven-model";
const UNIT_KEY = "temperature-unit";

const values = (steps: DraftStep[]): StepValues[] =>
  steps.map(({ program_id, celsius, minutes }) => ({ program_id, celsius, minutes }));

/** The model as Miele sent it. Kept in the browser, so it also shows before Enable is pressed. */
function useModel(status: Status | null): string | null {
  const label = status?.oven?.device?.deviceIdentLabel as { techType?: string } | undefined;
  const sent = label?.techType;
  useEffect(() => {
    if (sent) localStorage.setItem(MODEL_KEY, sent);
  }, [sent]);
  const model = sent || localStorage.getItem(MODEL_KEY);
  return model && model.replace(/^([A-Z]+)(\d)/, "$1 $2"); // DGC7440 is written DGC 7440
}

export function App() {
  const [form, setForm] = useState<FormSettings | null>(null);
  const [status, setStatus] = useState<Status | null>(null);
  const [offline, setOffline] = useState(false);
  const [steps, setSteps] = useState<DraftStep[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [planning, setPlanning] = useState(false);
  const [conversation, setConversation] = useState<Exchange[]>([]);
  const [showOptions, setShowOptions] = useState(false);
  // Kept in this page only: closing it ends the polling, and a new page starts disabled.
  const [enabled, setEnabled] = useState(false);
  const live = useRef(false);
  const [autoDisabled, setAutoDisabled] = useState(false);
  const limitMs = useRef(Infinity);
  const quietSince = useRef<number | null>(null);
  const alarmed = useRef(false);
  const opened = useRef(false);
  // Open while enabled. When the server loses the last one, it stops the oven.
  const connection = useRef<EventSource | null>(null);
  const nextKey = useRef(1);

  const switchTo = useCallback((on: boolean, automatic = false) => {
    live.current = on;
    quietSince.current = null;
    setEnabled(on);
    setAutoDisabled(automatic && !on);
    const old = connection.current;
    connection.current = on ? api.connect() : null;
    // The server stops the oven on "disable", and also if only the connection ends.
    if (on) old?.close();
    else void api.disable().catch(() => null).finally(() => old?.close());
  }, []);

  const refresh = useCallback(async () => {
    try {
      const next = await api.status(live.current);
      setStatus(next);
      setOffline(false);
      if (!opened.current && next.attach && !live.current) switchTo(true);
      opened.current = true;
      // After some errors the browser does not connect again by itself.
      if (live.current && connection.current?.readyState === EventSource.CLOSED) {
        connection.current = api.connect();
      }

      // An alarm left by a run ends only when a reading shows the oven idle, so look for one.
      const alarm = next.alerts.length > 0 && !next.polling_required;
      if (alarm && !alarmed.current && !live.current) switchTo(true);
      alarmed.current = alarm;

      if (!live.current || !next.quiet) {
        quietSince.current = null;
      } else {
        quietSince.current ??= Date.now();
        if (Date.now() - quietSince.current >= limitMs.current) switchTo(false, true);
      }
    } catch {
      quietSince.current = null;
      setOffline(true);
    }
  }, [switchTo]);

  useEffect(() => {
    let ended = false;
    let timer: number;
    let settings: FormSettings | null = null;
    const loop = async () => {
      if (!settings) {
        settings = await api.programs().catch(() => null);
        if (ended) return;
        if (settings) {
          setForm(settings);
          limitMs.current = settings.auto_disable_seconds * 1000;
          setSteps([{ ...settings.new_step, key: 0 }]);
        }
      }
      await refresh();
      if (!ended) {
        timer = window.setTimeout(loop, settings ? settings.refresh_seconds * 1000 : RETRY_MS);
      }
    };
    loop();
    return () => {
      ended = true;
      clearTimeout(timer);
    };
  }, [refresh]);

  const required = Boolean(status?.polling_required);
  const polling = enabled || required;
  const toggle = () => {
    switchTo(!polling);
    void refresh();
  };

  const alerts = offline
    ? [{ level: "danger" as const, message: NO_SERVER }]
    : (status?.alerts ?? []);
  useEffect(() => {
    document.title = alerts.length ? "⚠ Check the oven!" : "Oven control";
  }, [alerts.length]);

  const send = async (request: () => Promise<unknown>) => {
    setSending(true);
    setProblem(null);
    try {
      await request();
    } catch (error) {
      setProblem((error as Error).message);
    }
    await refresh();
    setSending(false);
  };

  const [unit, setUnit] = useState<Unit>(() => (localStorage.getItem(UNIT_KEY) === "C" ? "C" : "F"));
  const chooseUnit = (next: Unit) => {
    localStorage.setItem(UNIT_KEY, next);
    setUnit(next);
  };

  const model = useModel(status);
  const run = status?.run ?? null;
  const active = run?.state === "running" || run?.state === "stopping";
  const valid =
    steps.length > 0 &&
    steps.every((step) => {
      const program = form?.programs.find((p) => p.program_id === step.program_id);
      return program && step.minutes >= 1 && step.minutes <= program.max_minutes;
    });
  const canStart = polling && Boolean(status?.can_start) && valid && !offline && !sending && !planning;
  const canStop = Boolean(status?.can_stop) && !offline && !sending;
  const hint = active
    ? null
    : planning
      ? "Wait for the answer: it may change the steps."
    : !polling
      ? "Press Enable to connect to the oven first."
      : valid
        ? status?.start_blocked
        : steps.length
          ? "Every step needs a duration the oven allows."
          : "Add a step first.";

  return (
    <UnitContext value={unit}>
    <main>
      <header>
        <img src={logo} alt="Miele" />
        <h1>Oven control{model && ` – Miele ${model}`}</h1>
      </header>

      <div role="alert">
        {alerts.map((alert) => (
          <p key={alert.message} className={`banner ${alert.level}`}>
            {alert.message}
          </p>
        ))}
      </div>

      <OvenState
        status={status}
        programs={form?.programs ?? []}
        offline={offline}
        polling={polling}
        cooking={required}
        stopping={status?.run?.state === "stopping"}
        autoDisabled={autoDisabled}
        onToggle={toggle}
      />

      <section aria-labelledby="control-title">
        <div className="section-head">
          <h2 id="control-title">Control</h2>
          <div className="units" role="group" aria-label="Temperature unit">
            {(["F", "C"] as const).map((u) => (
              <button key={u} aria-pressed={unit === u} onClick={() => chooseUnit(u)}>
                °{u}
              </button>
            ))}
          </div>
        </div>

        {run && (
          <RunProgress
            run={run}
            programs={form?.programs ?? []}
            onClear={active ? undefined : () => send(api.clearRun)}
          />
        )}

        {!active && form && (
          <>
            <CookPlanner
              form={form}
              steps={values(steps)}
              busy={planning}
              onBusy={setPlanning}
              onSteps={(next) => setSteps(next.map((s) => ({ ...s, key: nextKey.current++ })))}
              history={conversation}
              onHistory={setConversation}
            />
            <fieldset className="editor" disabled={planning}>
              <StepsEditor
                form={form}
                steps={steps}
                onChange={setSteps}
                onAdd={() => setSteps([...steps, { ...form.new_step, key: nextKey.current++ }])}
              />
            </fieldset>
          </>
        )}

        {problem && (
          <p role="alert" className="banner danger">
            {problem}
          </p>
        )}

        <div className="buttons">
          <button
            className="start"
            disabled={!canStart}
            onClick={() => send(() => api.run(values(steps)))}
          >
            Start
          </button>
          <button className="stop" disabled={!canStop} onClick={() => send(api.stop)}>
            {run?.state === "stopping" ? "Stopping…" : "Stop"}
          </button>
          <button
            className="options"
            aria-expanded={showOptions && polling}
            disabled={!polling}
            onClick={() => setShowOptions(!showOptions)}
          >
            Available Options
          </button>
        </div>
        {hint && !offline && <p className="note">{hint}</p>}
        <p className="note">
          Stay near the oven while it cooks. Closing this page or pressing Disable stops the oven. This
          computer ends each step, not the oven's own timer: if it sleeps, loses power or goes offline,
          the oven keeps heating.
        </p>
      </section>

      {showOptions && polling && form && <OptionsPanel saved={form.programs} />}
    </main>
    </UnitContext>
  );
}
