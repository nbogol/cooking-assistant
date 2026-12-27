import type { FormSettings, Program, StepValues } from "../api";
import { duration } from "../format";
import { choices, setting, useUnit, type Unit } from "../temperature";

export type DraftStep = StepValues & { key: number };

interface Props {
  form: FormSettings;
  steps: DraftStep[];
  onChange: (steps: DraftStep[]) => void;
  onAdd: () => void;
}

/** The choices, and the current value if it is not one of them: switching °F/°C never changes it. */
const offered = (program: Program, unit: Unit, current: number) =>
  [...new Set([...choices(program, unit), current])].sort((a, b) => a - b);

const nearest = (values: number[], wanted: number) =>
  values.reduce((best, v) => (Math.abs(v - wanted) < Math.abs(best - wanted) ? v : best));

/** Whole numbers only; an empty field counts as 0. */
const whole = (text: string) => Math.max(0, Math.floor(Number(text) || 0));

function hints(steps: DraftStep[], programs: Map<number, Program>, limit: number): string[] {
  const used = steps.map((step) => programs.get(step.program_id));
  const found: string[] = [];
  if (used.some((p) => p?.needs_water)) {
    found.push("Fill the water container before you start.");
  }
  const attended = used.findLastIndex((p) => p?.needs_user_at_oven);
  if (attended >= 0) {
    const name = used[attended]?.name;
    found.push(
      attended > 0
        ? `Step ${attended + 1}: ${name} waits for you at the oven. Put it first to run the rest hands-free.`
        : `${name} waits for you at the oven: confirm the message on its display.`,
    );
  }
  steps.forEach((step, i) => {
    const before = steps[i - 1];
    if (before && step.celsius < before.celsius) {
      found.push(
        `Step ${i + 1} is cooler than step ${i}: it waits for the oven to cool down, and the run ends if that takes over ${limit} minutes.`,
      );
    }
  });
  return found;
}

export function StepsEditor({ form, steps, onChange, onAdd }: Props) {
  const unit = useUnit();
  const programs = new Map(form.programs.map((p) => [p.program_id, p]));
  const change = (key: number, values: Partial<StepValues>) =>
    onChange(steps.map((step) => (step.key === key ? { ...step, ...values } : step)));

  return (
    <>
      <h3>Program steps</h3>
      <ol className="steps">
        {steps.map((step, index) => {
          const program = programs.get(step.program_id);
          if (!program) return null;
          const tooLong = step.minutes > program.max_minutes;
          return (
            <li key={step.key} aria-label={`Step ${index + 1}`}>
              <span className="number">{index + 1}</span>
              <label className="mode">
                <span className="title">Mode</span>
                <select
                  value={step.program_id}
                  onChange={(event) => {
                    const next = programs.get(Number(event.target.value))!;
                    change(step.key, {
                      program_id: next.program_id,
                      celsius: nearest(choices(next, unit), step.celsius),
                    });
                  }}
                >
                  {form.programs.map((p) => (
                    <option key={p.program_id} value={p.program_id}>
                      {p.oven_name ? `${p.name} (${p.oven_name})` : p.name}
                    </option>
                  ))}
                </select>
              </label>
              <label className="temperature">
                <span className="title">Temperature</span>
                <select
                  value={step.celsius}
                  onChange={(event) => change(step.key, { celsius: Number(event.target.value) })}
                >
                  {offered(program, unit, step.celsius).map((celsius) => (
                    <option key={celsius} value={celsius}>
                      {setting(celsius, program.step_c, unit)}
                    </option>
                  ))}
                </select>
              </label>
              <fieldset>
                <legend className="title">Duration, once hot</legend>
                <label>
                  <input
                    type="number"
                    onClick={(event) => event.currentTarget.select()}
                    min={0}
                    max={program.max_minutes / 60}
                    value={String(Math.floor(step.minutes / 60))}
                    onChange={(event) =>
                      change(step.key, {
                        minutes: whole(event.target.value) * 60 + (step.minutes % 60),
                      })
                    }
                  />
                  h
                </label>
                <label>
                  <input
                    type="number"
                    onClick={(event) => event.currentTarget.select()}
                    min={0}
                    max={59}
                    value={String(step.minutes % 60)}
                    onChange={(event) =>
                      change(step.key, {
                        minutes:
                          Math.floor(step.minutes / 60) * 60 +
                          Math.min(59, whole(event.target.value)),
                      })
                    }
                  />
                  min
                </label>
                {tooLong && <span className="wrong">At most {duration(program.max_minutes)}</span>}
                {step.minutes === 0 && <span className="wrong">Set a time</span>}
              </fieldset>
              {steps.length > 1 && (
                <button
                  className="delete"
                  aria-label={`Delete step ${index + 1}`}
                  onClick={() => onChange(steps.filter((other) => other.key !== step.key))}
                >
                  Delete
                </button>
              )}
            </li>
          );
        })}
      </ol>
      <button className="add" disabled={steps.length >= form.max_steps} onClick={onAdd}>
        + Add step
      </button>
      <ul className="hints">
        {hints(steps, programs, form.preheat_limit_minutes).map((hint) => (
          <li key={hint}>{hint}</li>
        ))}
      </ul>
    </>
  );
}
