"""Untrusted text on the user's terminal (AGENTS.md §7).

Everything written by a model, an agent or a card is shown through one of these functions.
"""

import unicodedata

from rich.markdown import Markdown
from rich.text import Text


def printable(text: str) -> str:
    """`text` without control characters, for plain output. An escape sequence could
    otherwise move the cursor, recolour or retitle the user's terminal.
    """
    return "".join(
        character
        for character in text
        if character in "\n\t" or unicodedata.category(character) != "Cc"
    )


def literal(text: str) -> Text:
    """`text` for Rich, exactly as written: a plain `str` can contain Rich markup, which
    would style it, or stop the program if it is not valid.
    """
    return Text(printable(text))


def markdown(text: str) -> Markdown:
    """An answer with its Markdown formatting. A link is shown with its address: its text can say
    something else. HTML is shown as text. Rich leaves it out, and what a Markdown parser takes for
    HTML is often code, like `List<String>`.
    """
    document = Markdown(printable(text), hyperlinks=False)
    for block in document.parsed:
        if block.type == "html_block":
            block.type = "code_block"
        for part in block.children or []:
            if part.type == "html_inline":
                part.type = "text"
    return document
