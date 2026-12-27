"""Turns "What do you want to cook?" into oven steps, with Claude. It never talks to the oven.

The answer is only a proposal: the page fills in the steps, and the user presses Start.
"""

import asyncio
import json
import logging
import time
from typing import Literal

import anthropic
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from config import ROOT, secret, settings
from oven_control import PROGRAMS, OvenControl

log = logging.getLogger(__name__)

CONFIG = settings.planner
KEY_NAME = "ANTHROPIC_API_KEY"
NO_KEY = f"{KEY_NAME} is missing from .env. Add it and restart the server."
TIMES_FILE = ROOT / "config" / "cooking-times.md"
MAX_TOKENS = 16000  # includes Claude's thinking
SOUS_VIDE = 72
FoodFrom = Literal["frozen", "fridge", "room"]
FOOD_FROM = {"frozen": "frozen", "fridge": "from the fridge", "room": "at room temperature"}
ATTEMPTS = 2  # the second one tells Claude what was wrong


class PlanFailed(Exception):
    """There is no usable answer. The message is for the user."""


class PlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    program_id: int
    celsius: int
    minutes: int


class Plan(BaseModel):
    """Exactly what Claude returns, and what the page sends back as the earlier conversation."""

    model_config = ConfigDict(extra="forbid")
    question: str | None = Field(max_length=2000)
    title: str = Field(max_length=500)
    todo: list[str] = Field(max_length=40)
    steps: list[PlanStep] = Field(max_length=settings.run.max_steps)


class Exchange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request: str = Field(max_length=CONFIG.max_question_chars)
    plan: Plan


SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["question", "title", "todo", "steps"],
    "properties": {
        "question": {
            "type": ["string", "null"],
            "description": "One short question, or null. With a question, todo and steps are empty.",
        },
        "title": {"type": "string", "description": "The dish, in a few words."},
        "todo": {
            "type": "array",
            "items": {"type": "string"},
            "description": "What the user has to do, in order: at most 5 short sentences, without numbering.",
        },
        "steps": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["program_id", "celsius", "minutes"],
                "properties": {
                    "program_id": {"type": "integer", "enum": list(PROGRAMS)},
                    "celsius": {"type": "integer"},
                    "minutes": {"type": "integer", "description": "Counted from when it is hot."},
                },
            },
        },
    },
}


def _program(p: dict) -> str:
    name = f"{p['name']} ({p['oven_name']} on the oven)" if p["oven_name"] else p["name"]
    line = (
        f"- {p['program_id']}: {name}, {p['min_c']} to {p['max_c']} °C "
        f"in steps of {p['step_c']} °C, 1 to {p['max_minutes']} minutes"
    )
    if p["needs_water"]:
        line += "; the water container must be filled first"
    if p["needs_user_at_oven"]:
        line += "; someone must confirm a message at the oven before it starts"
    return line


SYSTEM = f"""\
You plan cooking for one home oven, a Miele DGC 7440 combi-steam oven. The user says what they want to cook. You answer \
with a short list of what they have to do, and with the oven steps. The app fills those steps into a form. The user \
checks them and presses Start, so nothing starts by itself.

Programs:
{chr(10).join(_program(p) for p in PROGRAMS.values())}

How the oven steps work:
- A temperature must be the program's minimum plus a whole number of its steps, for example 175 or 180 °C but not 177.
- The time of a step counts from when the oven has reached its temperature. Heating up comes on top of it, and the food is \
usually already inside then. Take that into account.
- Steps follow each other at once, without a pause, at most {settings.run.max_steps}. The user cannot be asked to do \
something between two steps.
- So if the food has to be taken out, unpacked, turned, glazed or joined by something else at a stage change, plan only the \
steps up to that point. Say in the list what comes next, and that they can then ask here for the next part. This always \
applies after Sous-vide: the plastic bag must be out of the oven before anything hotter, so Sous-vide is always the only step.
- Turning, basting or adding something in the middle of a step is fine: name the moment in the list.
- A step cooler than the one before first waits for the oven to cool down, which is slow. Avoid it.
- Not available: humidity control, bursts of steam, the food probe, other grill programs. Do not promise them.

The list (todo):
- At most 5 items, each one short sentence of about 15 words or less. No explanations, alternatives or recipe extras; the \
user can ask for more.
- Cover only what applies: preparation, water, when the food goes in (before Start, or once the oven is hot), what to do \
during cooking, how to tell that it is done.
- Do not repeat the oven steps in it; the user sees them below it.
- For meat, poultry, fish and eggs, give the safe core temperature and tell them to check it with a thermometer. Never plan \
something that leaves food unsafe, such as poultry that does not reach a safe core temperature or time, or many hours at a \
lukewarm temperature. If they ask for that, plan the nearest safe way and say so.
- If you assumed something, such as a weight, say it in a few words in the first item.

Questions:
- Each message says whether the food is frozen, from the fridge or at room temperature, if the user chose it on the page. If \
it is not chosen and the user did not say it, always ask for it with meat, poultry and fish; never assume that they are \
thawed. For other food, ask only if it matters.
- Plan for that state: frozen food needs longer, and a large frozen piece must thaw in the fridge first if it cannot be cooked \
safely from frozen. Meat, poultry or fish must not have been at room temperature for more than 2 hours.
- Otherwise ask only if the answer would clearly change the steps or matters for safety, such as the weight or thickness of a large \
piece of meat. Put everything into one short question.
- Do not ask about taste or small details, and do not ask again for something they answered or do not know: assume \
something reasonable and say so.

A later message may change the plan ("crispier", "it is 2 kg"). Then return the complete new list and all steps. The user may \
have changed the steps in the form by hand; the current ones come with each message.

If the request is not about cooking in this oven, or is impossible in it, leave the steps empty and say why in one item.

Write in the language of the user's latest message. Use the temperature unit named in the message, with the other one in \
brackets. In the steps, always use °C."""


TIMES = """

Below is a file with cooking times: the user's own notes, and the charts from the manual of this oven.
- If the food is in it, start from that program, temperature and time. Do not use another time from memory.
- Adjust only for a reason: other thickness, frozen food, or what the user asked for, such as softer or crispier.
- The user's own notes win over the charts.
- Safety wins over both. The charts list some fish and meat below the safe core temperature.
- If the food is not in it, use what you know. For a similar shape, time grows with weight to the power 2/3: twice the \
weight needs about 1.6 times as long.

<cooking_times>
{}
</cooking_times>"""


def _system() -> str:
    """Reads the file for every question, so that the user's notes count at once."""
    try:
        return SYSTEM + TIMES.format(TIMES_FILE.read_text(encoding="utf-8", errors="replace").strip())
    except OSError as error:
        log.warning("Claude gets no cooking times: %s", error)
        return SYSTEM


def _problem(plan: Plan) -> str | None:
    """Why this plan cannot be used, in words for Claude."""
    if plan.question:
        return "with a question, steps must be empty" if plan.steps else None
    if not plan.todo:
        return "todo is empty"
    for number, step in enumerate(plan.steps, 1):
        try:
            OvenControl.validate(step.program_id, step.celsius, step.minutes * 60)
        except ValueError as error:
            return f"step {number}: {error}"
    if len(plan.steps) > 1 and any(step.program_id == SOUS_VIDE for step in plan.steps):
        return "Sous-vide must be the only step: its bag has to be taken out before the next one"
    return None


def _messages(request: str, history: list[Exchange], steps: list[PlanStep], unit: str,
              food_from: FoodFrom | None) -> list:  # fmt: skip
    messages = []
    for old in history[-CONFIG.max_exchanges :]:
        messages.append({"role": "user", "content": old.request})
        messages.append({"role": "assistant", "content": old.plan.model_dump_json()})
    now = json.dumps([step.model_dump() for step in steps])
    food = FOOD_FROM[food_from] if food_from else "not chosen"
    text = (
        f"{request}\n\n(The food is: {food}. Steps in the form now: {now}. "
        f"Temperature unit for the text: °{unit}.)"
    )
    messages.append({"role": "user", "content": text})
    return messages


def _explain(error: anthropic.APIError) -> str:
    """Never includes the error's own text: it may repeat what was sent."""
    if isinstance(error, anthropic.AuthenticationError):
        return f"Claude did not accept {KEY_NAME}. Check it in .env and restart the server."
    if isinstance(error, anthropic.PermissionDeniedError):
        return f"The {KEY_NAME} may not use the model {CONFIG.model}."
    if isinstance(error, anthropic.NotFoundError):
        return f"Claude does not know the model {CONFIG.model}. Check config/app-config.json5."
    if isinstance(error, anthropic.RateLimitError):
        return "Too many requests to Claude, or the spend limit is reached. Try again later."
    if isinstance(error, anthropic.BadRequestError):
        if "credit balance" in str(error).lower():
            return "There is no credit left in the Claude Console. Add some under Billing."
        return "Claude refused the request. The server's log has the request ID."
    if isinstance(error, anthropic.APIStatusError):
        return "Claude has a problem right now. Try again in a minute."
    return "Claude cannot be reached. Check the internet connection."


class Planner:
    def __init__(self, client: anthropic.AsyncAnthropic | None = None):
        key = secret(KEY_NAME)
        if client is None and key:
            client = anthropic.AsyncAnthropic(api_key=key)
        self._client = client
        self._busy = False

    @property
    def available(self) -> bool:
        return self._client is not None

    @property
    def busy(self) -> bool:
        return self._busy

    async def plan(
        self,
        request: str,
        history: list[Exchange],
        steps: list[PlanStep],
        unit: str,
        food_from: FoodFrom | None = None,
    ) -> Plan:
        if not self._client:
            raise PlanFailed(NO_KEY)
        self._busy = True
        started = time.monotonic()
        try:
            async with asyncio.timeout(CONFIG.request_timeout_seconds):
                return await self._ask(_messages(request, history, steps, unit, food_from))
        except TimeoutError:
            raise PlanFailed("Claude took too long. Try again.") from None
        except anthropic.APIError as error:
            log.warning("Claude: %s, status %s, request %s", type(error).__name__,
                        getattr(error, "status_code", None), getattr(error, "request_id", None))  # fmt: skip
            raise PlanFailed(_explain(error)) from None
        finally:
            self._busy = False
            log.info("Claude: finished after %.1f s", time.monotonic() - started)

    async def _ask(self, messages: list) -> Plan:
        system = _system()
        for _ in range(ATTEMPTS):
            reply = await self._client.beta.messages.create(
                model=CONFIG.model,
                max_tokens=MAX_TOKENS,
                system=system,
                messages=messages,
                output_config={
                    "effort": CONFIG.effort,
                    "format": {"type": "json_schema", "schema": SCHEMA},
                },
                # If the model declines by mistake, Anthropic asks another one.
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
            usage = reply.usage
            log.info("Claude: %s, %s, %d tokens in, %d out",
                     reply.model, reply.stop_reason, usage.input_tokens, usage.output_tokens)  # fmt: skip
            if reply.stop_reason == "refusal":
                raise PlanFailed("Claude did not want to answer this. Try other words.")
            if reply.stop_reason != "end_turn":
                continue  # cut off, or not in the agreed form: only a new request helps
            text = next((b.text for b in reversed(reply.content) if b.type == "text"), "")
            try:
                plan = Plan.model_validate_json(text)
                problem = _problem(plan)
            except ValidationError as error:
                problem = "; ".join(e["msg"] for e in error.errors(include_input=False))
            if not problem:
                return plan
            log.warning("Claude: the plan cannot be used: %s", problem)
            if text:
                messages = [
                    *messages,
                    {"role": "assistant", "content": text},
                    {"role": "user", "content": f"The oven cannot do this: {problem}. Correct it."},
                ]
        raise PlanFailed("Claude's answer could not be used. Try again, or say it differently.")
