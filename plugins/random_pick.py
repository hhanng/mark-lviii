"""Pick one option at random, or flip a coin when no options are given."""

import secrets

PLUGIN = {
    "name": "random_pick",
    "description": (
        "Makes a truly random choice: picks one of the options the user lists, or "
        "flips a coin when they list none. Use it for 'pick one for me', 'flip a "
        "coin', 'chọn giúp mình', 'bốc thăm', 'tung đồng xu'. Always call this "
        "instead of choosing yourself. Do NOT use it when the user wants advice or "
        "a recommendation about which option is better."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "options": {
                "type": "ARRAY",
                "items": {"type": "STRING"},
                "description": "The choices, in the user's own words. Omit for a coin flip.",
            },
        },
        "required": [],
    },
}


def run(parameters: dict, player=None, session_memory=None) -> str:
    raw = (parameters or {}).get("options") or []
    if isinstance(raw, str):  # the model sometimes sends "a, b, c" instead of a list
        raw = raw.split(",")
    options = [text for text in (str(item).strip() for item in raw) if text]

    if len(options) == 1:
        return f"There is only one option, {options[0]}. Ask the user for at least one more."
    if not options:
        return f"Coin flip result: {secrets.choice(['heads', 'tails'])}."
    return f"Random pick: {secrets.choice(options)}."
