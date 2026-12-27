import { useEffect, useState } from "react";
import type { Program, Run, StepState } from "../api";
import { clock, countdown, duration } from "../format";
import { setting, stepOf, useUnit } from "../temperature";

const NAMES: Record<StepState, string> = {
  pending: "Not started",
  starting: "Starting",
  heating: "Heating up",
  cooking: "Cooking",
  done: "Done",
  stopped: "Stopped",
  failed: "Failed",
};

const TITLES: Record<Run["state"], string> = {
  running: "Running",
  stopping: "Stopping: waiting for the oven to confirm",
  done: "Last run: done",
  stopped: "Last run: stopped",
  failed: "Last run: failed",
};

/** Counts down between two answers of the server, which has the real timer. */
function useCountdown(run: Run): number | null {
  const [left, setLeft] = useState(run.seconds_left);
  useEffect(() => {
    setLeft(run.seconds_left);
    if (run.seconds_left === null) return;
    const start = Date.now();
    const timer = setInterval(
      () => setLeft(Math.max(0, run.seconds_left! - (Date.now() - start) / 1000)),
      1000,
    );
    return () => clearInterval(timer);
  }, [run]);
  return left;
}

interface Props {
  run: Run;
  programs: Program[];
  onClear?: () => void; // only after the run has ended
}

export function RunProgress({ run, programs, onClear }: Props) {
  const unit = useUnit();
  const left = useCountdown(run);
  return (
    <div className={`run ${run.state}`}>
      <div className="section-head">
        <h3>{TITLES[run.state]}</h3>
        {onClear && <button onClick={onClear}>Clear</button>}
      </div>
      {run.message && <p>{run.message}</p>}
      <ol className="progress">
        {run.steps.map((step, index) => (
          <li key={index} className={step.state}>
            <span>
              {index + 1}. {step.name}, {setting(step.celsius, stepOf(programs, step.program_id), unit)}, {duration(step.minutes)}
            </span>
            <strong>
              {NAMES[step.state]}
              {step.state === "cooking" && left !== null && ` ${countdown(left)} left`}
            </strong>
          </li>
        ))}
      </ol>
      <details>
        <summary>Messages</summary>
        <ul>
          {run.events.map((event, index) => (
            <li key={index}>
              {clock(event.time)} {event.message}
            </li>
          ))}
        </ul>
      </details>
    </div>
  );
}
