import { useRef, useState, type FormEvent } from "react";
import { api, type Exchange, type FoodFrom, type FormSettings, type StepValues } from "../api";
import { useUnit } from "../temperature";

const FOOD_FROM: [FoodFrom, string][] = [
  ["frozen", "Frozen"],
  ["fridge", "From fridge"],
  ["room", "Room temperature"],
];

interface Props {
  form: FormSettings;
  steps: StepValues[];
  busy: boolean;
  onBusy: (busy: boolean) => void;
  onSteps: (steps: StepValues[]) => void;
  history: Exchange[];
  onHistory: (history: Exchange[]) => void;
}

/** Claude's text is shown as plain text, never as HTML. */
export function CookPlanner({ form, steps, busy, onBusy, onSteps, history, onHistory }: Props) {
  const unit = useUnit();
  const [text, setText] = useState("");
  const [foodFrom, setFoodFrom] = useState<FoodFrom | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const field = useRef<HTMLInputElement>(null);
  const last = history.at(-1);
  const plan = last?.plan;

  // A question about the food's state can be answered with the radio buttons alone.
  const chosen = plan?.question && FOOD_FROM.find(([value]) => value === foodFrom)?.[1];
  const request = text.trim() || chosen || "";

  const ask = async (event: FormEvent) => {
    event.preventDefault();
    if (!request || busy) return;
    onBusy(true);
    setProblem(null);
    try {
      const next = await api.plan({ request, history, steps, unit, food_from: foodFrom });
      onHistory([...history, { request, plan: next }]);
      if (next.steps.length) onSteps(next.steps);
      setText("");
    } catch (error) {
      setProblem((error as Error).message); // the text stays, to try again
    }
    onBusy(false);
  };

  const startOver = () => {
    onHistory([]);
    onSteps([]);
    setProblem(null);
    setText("");
    setFoodFrom(null);
    field.current?.focus();
  };

  const label = !plan
    ? "What do you want to cook?"
    : plan.question
      ? "Your answer"
      : "Change something?";

  return (
    <div className="planner">
      {last && plan && (
        <div className="plan" aria-live="polite">
          <p className="note">You: {last.request}</p>
          {plan.question ? (
            <p className="question">{plan.question}</p>
          ) : (
            <>
              <h3>{plan.title}</h3>
              <ol>
                {plan.todo.map((item, i) => (
                  <li key={i}>{item}</li>
                ))}
              </ol>
              <p className="note">
                {plan.steps.length
                  ? "The program steps below were updated. AI can be wrong: check them, then press Start."
                  : "The program steps below were not changed."}
              </p>
            </>
          )}
        </div>
      )}
      <form onSubmit={ask}>
        <label htmlFor="cook">{label}</label>
        <div className="ask">
          <input
            id="cook"
            ref={field}
            type="text"
            autoComplete="off"
            value={text}
            maxLength={form.max_question_chars}
            disabled={Boolean(form.planner_missing)}
            readOnly={busy}
            placeholder={plan ? "" : "For example: whole chicken, 1.6 kg, crispy skin"}
            onChange={(event) => setText(event.target.value)}
          />
          <button disabled={busy || !request || Boolean(form.planner_missing)}>
            {busy ? "Thinking…" : "Ask AI"}
          </button>
          {history.length > 0 && (
            <button type="button" className="again" disabled={busy} onClick={startOver}>
              Start over
            </button>
          )}
        </div>
        <fieldset className="from" disabled={busy || Boolean(form.planner_missing)}>
          <legend>The food is</legend>
          {FOOD_FROM.map(([value, name]) => (
            <label key={value}>
              <input
                type="radio"
                name="food-from"
                checked={foodFrom === value}
                onChange={() => setFoodFrom(value)}
              />
              {name}
            </label>
          ))}
        </fieldset>
      </form>
      {form.planner_missing && <p className="note">{form.planner_missing}</p>}
      {problem && (
        <p role="alert" className="wrong">
          {problem}
        </p>
      )}
    </div>
  );
}
