import { createContext, useContext } from "react";
import type { Program } from "./api";

export type Unit = "F" | "C";
export const UnitContext = createContext<Unit>("F");
export const useUnit = () => useContext(UnitContext);

type Limits = Pick<Program, "min_c" | "max_c" | "step_c">;

const C_CHOICE_STEP = 10; // degrees between two choices in °C
const toF = (celsius: number) => (celsius * 9) / 5 + 32;

// Printed in Miele's US manual (no. 11 923 940), where the nearest 5 °F would be another number.
const MIELE_F: Record<number, number> = { 100: 212, 200: 395, 230: 450 };

/**
 * The °F Miele uses for a °C setting: the nearest 5 °F, but exact for programs with steps of 1 °C
 * (Sous-vide). The API itself only takes °C.
 */
function mieleF(celsius: number, step: number): number {
  if (step < 5) return Math.round(toF(celsius));
  return MIELE_F[celsius] ?? Math.round(toF(celsius) / 5) * 5;
}

const both = (celsius: number, fahrenheit: number, unit: Unit) =>
  unit === "F" ? `${fahrenheit} °F (${celsius} °C)` : `${celsius} °C (${fahrenheit} °F)`;

/** A temperature the oven measured, to the degree. */
export const measured = (celsius: number | null, unit: Unit) =>
  celsius === null ? "–" : both(Math.round(celsius), Math.round(toF(celsius)), unit);

/** A temperature that is set, with Miele's numbers. */
export const setting = (celsius: number | null, step: number, unit: Unit) =>
  celsius === null ? "–" : both(Math.round(celsius), mieleF(Math.round(celsius), step), unit);

/** What can be chosen, in °C: everything the oven takes for °F, and every 10 degrees for °C. */
export function choices({ min_c, max_c, step_c }: Limits, unit: Unit): number[] {
  const count = Math.floor((max_c - min_c) / step_c) + 1;
  const accepted = Array.from({ length: count }, (_, i) => min_c + i * step_c);
  return unit === "F" ? accepted : accepted.filter((c) => c % C_CHOICE_STEP === 0);
}

/** The step of a program in °C. A program that is not known here is shown to the degree. */
export const stepOf = (programs: Program[], id: number) =>
  programs.find((p) => p.program_id === id)?.step_c ?? 1;
