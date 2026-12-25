"""Display helpers shared by the Streamlit tabs. No Streamlit calls here, so tests can import it freely."""
from __future__ import annotations


def escape_dollars(text: str) -> str:
    """Streamlit renders $...$ as math. Escape for display only; the stored report file is not changed (spec 11)."""
    return text.replace("$", "\\$")


def money(value: float) -> str:
    """Dollar text for display, with the sign before the dollar sign. Escaped for Streamlit markdown."""
    amount = float(value)
    text = f"-${abs(amount):,.2f}" if amount < 0 else f"${amount:,.2f}"
    return escape_dollars(text)
